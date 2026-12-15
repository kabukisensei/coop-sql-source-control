using Newtonsoft.Json.Linq;

namespace CoopSqlSourceControl.Core
{
    /// <summary>
    /// The `checkouts` object of `sqlsc status --json`: whether the checkouts could be read
    /// and, when not, why. An older sqlsc does not send it; then there is none (null).
    /// </summary>
    public sealed class CheckoutsInfo
    {
        public const string Ok = "ok";
        public const string NotConfigured = "not_configured";
        public const string Unreachable = "unreachable";
        public const string AccessDenied = "access_denied";
        public const string SignInRequired = "sign_in_required";

        public CheckoutsInfo(string state, string lockTarget, string message, string code)
        {
            State = state;
            LockTarget = lockTarget;
            Message = message;
            Code = code;
        }

        public string State { get; }
        public string Kind { get; private set; }
        public string Server { get; private set; }
        public string Database { get; private set; }
        public bool? Configured { get; private set; }

        /// <summary>The target the checkouts are read from; null when sqlsc.yml names none that can hold them.</summary>
        public string LockTarget { get; }

        /// <summary>Why they could not be read, in sqlsc's words (already free of anything secret); null when they were.</summary>
        public string Message { get; }

        /// <summary>The Entra error code, when Azure gave one; null otherwise.</summary>
        public string Code { get; }

        /// <summary>Reads `checkouts` from a status answer. Null when it is absent or not an object.</summary>
        public static CheckoutsInfo From(JObject status)
        {
            var block = status == null ? null : status["checkouts"] as JObject;
            if (block == null)
            {
                return null;
            }

            return new CheckoutsInfo(Text(block, "state"), Text(block, "lock_target"), Text(block, "message"), Text(block, "code"))
            {
                Kind = Text(block, "kind"),
                Server = Text(block, "server"),
                Database = Text(block, "database"),
                Configured = block["configured"]?.Type == JTokenType.Boolean ? (bool?)block["configured"] : null,
            };
        }

        /// <summary>A text field; null when it is absent, null, empty or not a plain value.</summary>
        private static string Text(JObject block, string name)
        {
            var value = block[name] as JValue;
            if (value == null || value.Type != JTokenType.String)
            {
                return null;
            }

            var text = (string)value.Value;
            return string.IsNullOrWhiteSpace(text) ? null : text.Trim();
        }
    }

    /// <summary>
    /// What the window shows about the checkouts after a Refresh, before anyone tries to
    /// Commit. It only tells: whether a commit is allowed is decided by sqlsc alone, and the
    /// window never offers `--force` and never edits sqlsc.yml.
    /// </summary>
    public sealed class CheckoutsBanner
    {
        public const string NotConfiguredText =
            "Checkouts are not set up for this target. You can compare, but Commit is blocked until a shared checkout database is configured.";

        /// <summary>
        /// What "Copy example" puts on the clipboard: the lines sqlsc.yml needs, with
        /// placeholders for the person to fill in. Nothing here is written anywhere by the
        /// add-in.
        /// </summary>
        public const string ExampleYaml =
            "# Merge these settings into sqlsc.yml. Use the same database and repo scope for every clone.\n"
            + "locks:\n"
            + "  target: checkout-locks\n"
            + "\n"
            + "# Add checkout-locks under the existing targets. Do not add a second `targets:`.\n"
            + "targets:\n"
            + "  checkout-locks:\n"
            + "    kind: azure_sql\n"
            + "    server: <server>.database.windows.net\n"
            + "    database: <database>\n"
            + "    auth: entra\n";

        private CheckoutsBanner(string text, bool offersCopyExample, string signInTarget)
        {
            Text = text;
            OffersCopyExample = offersCopyExample;
            SignInTarget = signInTarget;
        }

        public string Text { get; }

        /// <summary>Show the "Copy example" button (only when no checkout database is configured).</summary>
        public bool OffersCopyExample { get; }

        /// <summary>
        /// The target to offer "Sign in to Azure" for, or null for no offer. Only ever set
        /// when Azure wants a sign-in for the checkout database; never for a refused access.
        /// </summary>
        public string SignInTarget { get; }

        public bool OffersSignIn => SignInTarget != null;

        /// <summary>
        /// The banner for a status answer's checkouts; null when there is nothing to show
        /// (they were read, or sqlsc is older and did not say).
        /// </summary>
        public static CheckoutsBanner For(CheckoutsInfo checkouts)
        {
            if (checkouts == null || checkouts.State == null || checkouts.State == CheckoutsInfo.Ok)
            {
                return null;
            }

            var where = checkouts.LockTarget == null ? "The checkout database" : "The checkout database (" + checkouts.LockTarget + ")";
            var said = checkouts.Message == null ? string.Empty : " " + checkouts.Message;
            switch (checkouts.State)
            {
                case CheckoutsInfo.NotConfigured:
                    return new CheckoutsBanner(NotConfiguredText, true, null);
                case CheckoutsInfo.Unreachable:
                    return new CheckoutsBanner(where + " could not be reached, so nobody's checkouts are known and Commit is blocked." + said, false, null);
                case CheckoutsInfo.AccessDenied:
                    // Signed in already: another sign-in cannot help, so none is offered.
                    return new CheckoutsBanner(where + " refused access, so nobody's checkouts are known and Commit is blocked." + said, false, null);
                case CheckoutsInfo.SignInRequired:
                    return checkouts.LockTarget == null
                        ? new CheckoutsBanner(where + " needs a new Azure sign-in, so Commit is blocked." + said, false, null)
                        : new CheckoutsBanner(
                            "Checkouts are kept in " + checkouts.LockTarget + ". " + SignInPolicy.Prompt(checkouts.LockTarget, checkouts.Code),
                            false,
                            checkouts.LockTarget);
                default:
                    // A state a newer sqlsc has and this add-in does not know: its own words, no button.
                    return checkouts.Message == null
                        ? null
                        : new CheckoutsBanner("Checkouts could not be read (" + checkouts.State + ")." + said, false, null);
            }
        }
    }
}
