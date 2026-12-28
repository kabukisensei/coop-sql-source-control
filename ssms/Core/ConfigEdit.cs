using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using Newtonsoft.Json.Linq;

namespace CoopSqlSourceControl.Core
{
    public static class RepoActions
    {
        public static bool CanAdd(bool hasConfig, string server, string database, CliResult listing)
        {
            if (!hasConfig || string.IsNullOrWhiteSpace(server) || string.IsNullOrWhiteSpace(database)
                || listing == null || !listing.Ok || listing.ExitCode != 0 || !(listing.Json["targets"] is JArray rows))
            {
                return false;
            }

            var targets = TargetInfo.ListFrom(listing.Json);
            return targets.Count == rows.Count && targets.All(t => t.Problem == null
                && !string.IsNullOrWhiteSpace(t.Server) && !string.IsNullOrWhiteSpace(t.Database)
                && t.Server != "(not looked up)" && !t.Server.Contains("[removed]") && !t.Database.Contains("[removed]")
                && !(string.Equals(Endpoint(server), Endpoint(t.Server), StringComparison.OrdinalIgnoreCase)
                    && string.Equals(database.Trim(), t.Database.Trim(), StringComparison.OrdinalIgnoreCase)));
        }

        // Preserve instance names and ports. Two instances on one host can have different databases.
        private static string Endpoint(string server)
        {
            return Regex.Replace(server.Trim(), "^tcp:", "", RegexOptions.IgnoreCase).Trim();
        }

        public static string SuggestedName(string database)
        {
            var name = Regex.Replace(database ?? "", "[^A-Za-z0-9._-]+", "-").Trim('-', '.', '_');
            if (name.Length == 0)
            {
                return InitPlan.DefaultTargetName;
            }

            name = name.Substring(0, Math.Min(name.Length, InitPlan.MaxTargetNameLength));
            if (InitPlan.TargetNameProblem(name) != null)
            {
                name = "db-" + name;
            }

            return name.Substring(0, Math.Min(name.Length, InitPlan.MaxTargetNameLength));
        }

        public static bool CanSetCheckout(CheckoutsInfo info)
        {
            if (info == null || info.Configured == true)
            {
                return false;
            }

            if (info.State == CheckoutsInfo.NotConfigured)
            {
                return info.LockTarget == null;
            }

            // The working database can be the implicit host even when its lock read failed.
            return info.Configured == false && (info.State == CheckoutsInfo.Ok || info.State == CheckoutsInfo.Unreachable
                || info.State == CheckoutsInfo.AccessDenied || info.State == CheckoutsInfo.SignInRequired);
        }

        public static string Describe(CheckoutsInfo info)
        {
            if (info == null || info.State == null)
            {
                return "Checkout settings are unavailable. Refresh with an up-to-date sqlsc.";
            }

            var host = string.Join(" / ", new[] { info.LockTarget, info.Kind, info.Server, info.Database }
                .Where(value => !string.IsNullOrWhiteSpace(value)));
            string reason;
            switch (info.State)
            {
                case CheckoutsInfo.Ok:
                    reason = info.Configured == false ? "The working database holds checkouts by default." : "Checkouts can be read.";
                    break;
                case CheckoutsInfo.NotConfigured:
                    reason = "Commit needs a checkout database that can hold the lock table.";
                    break;
                case CheckoutsInfo.AccessDenied:
                    reason = "The checkout database refused access.";
                    break;
                case CheckoutsInfo.SignInRequired:
                    reason = "Sign in to Azure to read checkouts.";
                    break;
                default:
                    reason = "The checkout database could not be read.";
                    break;
            }

            return info.State + (host.Length == 0 ? "" : "   " + host) + "\n" + reason
                + (string.IsNullOrWhiteSpace(info.Message) ? "" : "\n" + info.Message)
                + (CanSetCheckout(info) ? "" : "\nChanging an existing checkout host is unavailable here. Edit sqlsc.yml to change it.");
        }
    }

    /// <summary>One validated set of fields for init, adding a target, and checkout setup.</summary>
    public sealed class TargetPlan
    {
        public const string CheckoutName = "checkout-locks";
        public const string CheckoutRule = "Use an approved shared database the whole team can reach. "
            + "Coop never creates it for you. The first checkout creates the lock table and needs permission to do so.";

        public string Name { get; }
        public string Kind { get; }
        public string Server { get; }
        public string Database { get; }
        public bool Checkout { get; }

        public TargetPlan(string name, string kind, string server, string database, bool checkout)
        {
            if (new[] { name, kind, server, database }.Any(InitPlan.HasControlCharacter))
            {
                throw new ArgumentException("A target setting contains a control character.");
            }

            Name = (name ?? "").Trim();
            var problem = InitPlan.TargetNameProblem(Name);
            if (problem != null)
            {
                throw new ArgumentException(problem);
            }

            Server = (server ?? "").Trim();
            Database = (database ?? "").Trim();
            if (Server.Length == 0 || Database.Length == 0)
            {
                throw new ArgumentException(checkout ? "A shared checkout database needs both its server and its database."
                    : "Enter both the server and the database.");
            }

            var selected = TargetKinds.Find(kind);
            if (selected == null || (checkout && !selected.Tables))
            {
                throw new ArgumentException(checkout ? "Choose a kind for the checkout database that can hold a table."
                    : "Choose the kind of database.");
            }

            Kind = selected.Name;
            Checkout = checkout;
        }

        public IEnumerable<string> InitLocksArguments(string working)
        {
            if (!Checkout || Name == working)
            {
                throw new ArgumentException("Choose a different target name. The checkout database uses " + Name + ".");
            }

            var args = new List<string> { "--locks-server", Server, "--locks-database", Database, "--locks-kind", Kind };
            if (Name != CheckoutName)
            {
                args.AddRange(new[] { "--locks-name", Name });
            }

            return args;
        }

        public IList<string> AddArguments(string revision = null)
        {
            var args = new List<string> { "targets", "add", Name, "--kind", Kind, "--server", Server, "--database", Database };
            if (Checkout && revision == null)
            {
                args.Add("--preview-locks");
            }

            return WithRevision(args, revision);
        }

        public static IList<string> LocksArguments(string name, string revision = null)
        {
            var problem = InitPlan.TargetNameProblem(name);
            if (problem != null)
            {
                throw new ArgumentException(problem);
            }

            return WithRevision(new List<string> { "locks", "set-target", name }, revision);
        }

        private static IList<string> WithRevision(List<string> args, string revision)
        {
            if (revision != null)
            {
                if (!EditProposal.ValidRevision(revision))
                {
                    throw new ArgumentException("Review the current file before writing.");
                }

                args.AddRange(new[] { "--write", "--if-unchanged", revision });
            }

            return args.AsReadOnly();
        }
    }

    public sealed class EditProposal
    {
        public string Text { get; private set; }
        public int Line { get; private set; }
        public string Revision { get; private set; }
        public bool Written { get; private set; }
        public bool CanApply { get; private set; }

        internal static bool ValidRevision(string value) => value != null && Regex.IsMatch(value, @"\A[a-f0-9]{64}\z");

        public static EditProposal Read(CliResult result, bool checkout = false)
        {
            var root = result?.Json;
            var part = checkout ? root?["checkout"] as JObject : root;
            var proposal = new EditProposal();
            if (part == null)
            {
                return proposal;
            }

            proposal.Text = part["proposal"]?.Type == JTokenType.String ? (string)part["proposal"] : null;
            proposal.Revision = part["revision"]?.Type == JTokenType.String ? (string)part["revision"] : null;
            if (part["line"]?.Type == JTokenType.Integer && int.TryParse(part["line"].ToString(), out var line))
            {
                proposal.Line = line;
            }

            var success = result.ExitCode == 0 && root["ok"]?.Type == JTokenType.Boolean && (bool)root["ok"]
                && root["written"]?.Type == JTokenType.Boolean && root["error"] == null;
            proposal.Written = success && (bool)root["written"];
            proposal.CanApply = success && !proposal.Written && proposal.Line > 0 && ValidRevision(proposal.Revision)
                && !string.IsNullOrWhiteSpace(proposal.Text);
            return proposal;
        }
    }

    /// <summary>A review belongs to one immutable plan. A confirmation can be consumed only once.</summary>
    public sealed class EditFlow
    {
        private readonly TargetPlan plan;
        private readonly EditProposal target;
        private readonly EditProposal locks;

        public EditFlow(TargetPlan plan, CliResult preview)
        {
            this.plan = plan;
            target = EditProposal.Read(preview);
            locks = plan.Checkout ? EditProposal.Read(preview, true) : null;
            CanConfirm = target.CanApply && (locks == null || locks.CanApply);
            Problem = CanConfirm ? null : preview?.ErrorMessage ?? "sqlsc did not return a complete proposal. Review the file manually.";
        }

        public bool CanConfirm { get; private set; }
        public string Problem { get; }
        public string Yaml => (target.Text ?? "") + (locks?.Text ?? "");
        public string Location => "Line " + target.Line + (locks == null || locks.Text == null ? ""
            : " for the target, then line " + locks.Line + " for checkout settings");
        public string Review => target.Text + (locks?.Text == null ? "" : "\n" + locks.Text);

        public async Task<string> ApplyAsync(bool confirmed, Func<TargetPlan, string, CancellationToken, Task<CliResult>> add,
            Func<string, string, CancellationToken, Task<CliResult>> setTarget, CancellationToken token)
        {
            if (!CanConfirm || !confirmed)
            {
                return Problem ?? "Review and confirm the proposed changes first.";
            }

            CanConfirm = false;
            token.ThrowIfCancellationRequested();
            var added = await add(plan, target.Revision, token);
            if (!EditProposal.Read(added).Written)
            {
                return added?.ErrorMessage ?? "Could not verify the target write. Check sqlsc.yml before trying again.";
            }

            if (locks != null)
            {
                const string partial = "The target was added. Check locks.target in sqlsc.yml before continuing. ";
                if (token.IsCancellationRequested)
                {
                    return partial + "Checkout setup was cancelled.";
                }

                try
                {
                    var linked = await setTarget(plan.Name, locks.Revision, token);
                    if (!EditProposal.Read(linked).Written)
                    {
                        return partial + (linked?.ErrorMessage ?? "Could not verify checkout setup.");
                    }
                }
                catch (Exception exc) when (!(exc is OutOfMemoryException))
                {
                    return partial + exc.Message;
                }
            }

            return null;
        }
    }
}
