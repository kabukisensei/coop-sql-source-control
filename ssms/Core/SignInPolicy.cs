using System.Collections.Generic;
using Newtonsoft.Json.Linq;

namespace CoopSqlSourceControl.Core
{
    /// <summary>
    /// The error kinds the window acts on, as sqlsc writes them in `error.kind` when a
    /// database cannot be opened (see "Signing in to Azure" in the main README).
    /// </summary>
    public static class ErrorKinds
    {
        /// <summary>Azure wants a fresh interactive sign-in. The only kind the sign-in button answers.</summary>
        public const string SignInRequired = "sign_in_required";

        /// <summary>From `sqlsc sign-in`: the prompt was closed, interrupted or not finished in time.</summary>
        public const string SignInCancelled = "sign_in_cancelled";

        /// <summary>The Azure CLI is not installed, so there is nothing to sign in with.</summary>
        public const string AzureCliUnavailable = "azure_cli_unavailable";

        /// <summary>Signed in, but the account cannot open the database. Signing in again cannot help.</summary>
        public const string DatabaseAccessDenied = "database_access_denied";

        /// <summary>Not sqlsc's: SqlscRunner's own kind when the user pressed Cancel.</summary>
        public const string Cancelled = "cancelled";
    }

    /// <summary>
    /// What the window runs, by the name its button has. Refresh only reads, so it is
    /// the one thing the window may run again by itself after a sign-in. Everything in
    /// Writes changes the repo, the lock table or the database.
    /// </summary>
    public static class Operations
    {
        public const string Refresh = "Refresh";
        public const string OpenRepo = "Open repo";
        public const string Diff = "Diff";
        public const string Commit = "Commit";
        public const string GetLatest = "Get latest";
        public const string CheckOut = "Check out";
        public const string CheckIn = "Check in";
        public const string UndoCheckout = "Undo checkout";
        public const string Release = "Release";
        public const string TrackRows = "Track rows";

        /// <summary>Not a button today (`sqlsc deploy` runs from the command line); named so the rule covers it.</summary>
        public const string Deploy = "Deploy";

        /// <summary>Every operation that changes something. None of them is ever run again by the window.</summary>
        public static readonly IList<string> Writes = new List<string>
        {
            Commit, GetLatest, CheckOut, CheckIn, UndoCheckout, Release, TrackRows, Deploy,
        }.AsReadOnly();
    }

    /// <summary>What the window does once `sqlsc sign-in` has finished.</summary>
    public sealed class SignInOutcome
    {
        public SignInOutcome(bool retryRefresh, bool offerSignIn, string message)
        {
            RetryRefresh = retryRefresh;
            OfferSignIn = offerSignIn;
            Message = message;
        }

        /// <summary>Run Refresh again, once. Never true for anything but Refresh.</summary>
        public bool RetryRefresh { get; }

        /// <summary>Leave the Sign in to Azure button up, so the user can try again.</summary>
        public bool OfferSignIn { get; }

        /// <summary>The status line; null when Refresh is run again (its own answer is the status).</summary>
        public string Message { get; }
    }

    /// <summary>
    /// The rules for signing in from the window, kept apart from the window so they can
    /// be tested. sqlsc never asks for a sign-in on its own; when a command answers
    /// `sign_in_required` the window offers a button, and this decides what follows.
    ///
    /// Only Refresh is ever run again, and at most once for one click of the button. A
    /// command that writes (Commit, Get latest, Check in, ...) is never run again by the
    /// window: the user asked for it before signing in and runs it again when they still
    /// want it. A cancelled sign-in runs nothing. `database_access_denied` and
    /// `azure_cli_unavailable` never offer the button: signing in cannot fix them, so
    /// offering it would only send the user round in a circle.
    /// </summary>
    public static class SignInPolicy
    {
        public const string CancelledText = "Sign-in cancelled. Nothing was changed.";

        private const string TimeoutCode = "timeout";

        /// <summary>True for the one failure the Sign in to Azure button answers.</summary>
        public static bool OffersSignIn(string errorKind)
        {
            return errorKind == ErrorKinds.SignInRequired;
        }

        /// <summary>True when the window may run the operation again by itself after a sign-in.</summary>
        public static bool MayRunAgain(string operation, bool alreadyRetried)
        {
            return !alreadyRetried && operation == Operations.Refresh;
        }

        /// <summary>The status line next to the button: the target, why, and what to click.</summary>
        public static string Prompt(string target, string errorCode)
        {
            var code = string.IsNullOrWhiteSpace(errorCode) ? string.Empty : " (" + errorCode.Trim() + ")";
            return (string.IsNullOrWhiteSpace(target) ? "This database" : target.Trim())
                + ": Azure needs you to sign in again" + code
                + ". Click Sign in to Azure and finish the prompt that opens; nothing was changed.";
        }

        /// <summary>The status line while `sqlsc sign-in` runs.</summary>
        public static string Waiting(string target)
        {
            return "Signing in to Azure for " + target
                + "… Finish the sign-in prompt that opens (it may be behind this window). Cancel stops it.";
        }

        /// <summary>
        /// What follows `sqlsc sign-in` for `target`, offered because `operation` failed.
        /// `signIn` is its answer (null when the add-in could not run it), `alreadyRetried`
        /// whether this click has already led to a Refresh.
        /// </summary>
        public static SignInOutcome After(string target, string operation, CliResult signIn, bool alreadyRetried)
        {
            if (signIn == null)
            {
                return new SignInOutcome(false, false, "The sign-in could not be run.");
            }

            if (Succeeded(signIn))
            {
                return MayRunAgain(operation, alreadyRetried)
                    ? new SignInOutcome(true, false, null)
                    : new SignInOutcome(false, false, "Signed in to Azure for " + target + ". " + RunItAgain(operation));
            }

            if (signIn.ErrorKind == ErrorKinds.Cancelled)
            {
                return new SignInOutcome(false, true, CancelledText);
            }

            if (signIn.ErrorKind == ErrorKinds.SignInCancelled)
            {
                // A timeout is sqlsc stopping the prompt, not the user: its message says so.
                var timedOut = signIn.ErrorCode == TimeoutCode && !string.IsNullOrWhiteSpace(signIn.ErrorMessage);
                return new SignInOutcome(false, true, timedOut ? signIn.ErrorMessage : CancelledText);
            }

            var message = string.IsNullOrWhiteSpace(signIn.ErrorMessage) ? "The sign-in did not succeed." : signIn.ErrorMessage;
            return new SignInOutcome(false, OffersSignIn(signIn.ErrorKind), message);
        }

        /// <summary>
        /// True only when sqlsc says the sign-in was verified: it acquired a token after
        /// `az login`. An answer that is merely ok, from some other sqlsc, is not enough.
        /// </summary>
        public static bool Succeeded(CliResult signIn)
        {
            if (signIn == null || !signIn.Ok)
            {
                return false;
            }

            var verified = signIn.Json["verified"];
            return verified != null && verified.Type == JTokenType.Boolean && verified.Value<bool>();
        }

        private static string RunItAgain(string operation)
        {
            if (operation == Operations.Refresh)
            {
                return "Press Refresh to compare again.";
            }

            return string.IsNullOrWhiteSpace(operation)
                ? "Nothing was run again; repeat what you were doing when you are ready."
                : operation.Trim() + " was not run again; run it again when you are ready.";
        }
    }
}
