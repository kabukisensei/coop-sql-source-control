using System;
using System.Collections.Generic;
using System.Linq;
using Newtonsoft.Json.Linq;

namespace CoopSqlSourceControl.Core
{
    /// <summary>
    /// The status line after a Refresh, from `sqlsc status --json`. Since sqlsc 1.0.22 the
    /// answer says in `completeness` whether everything in scope was compared: an object
    /// type the database could not be read for, a file with merge conflict markers or a
    /// migration history that could not be read leaves something out, and then no
    /// difference found does not mean the repo matches. An answer without `completeness`
    /// (an older sqlsc) is read as complete.
    /// </summary>
    public static class StatusReport
    {
        private const string FacetUnread = "catalog_facet_unread";
        private const string ObjectUnread = "object_unread";
        private const string MergeConflict = "merge_conflict";
        private const string HistoryUnknown = "migration_history_unknown";

        public static string Describe(string target, JObject status)
        {
            var changes = ChangeInfo.ListFrom(status);
            var pending = MigrationInfo.PendingFrom(status);
            var warnings = (status?["warnings"] as JArray)?.Select(w => w.ToString()).ToList() ?? new List<string>();
            // The legacy warning can include raw driver text. When there is a banner,
            // show only the sanitized reason from checkouts.message for that failure.
            if (warnings.Count > 0 && CheckoutsBanner.For(Checkouts(status)) != null)
            {
                warnings.RemoveAll(w => w.StartsWith("Checkouts could not be read:", StringComparison.Ordinal)
                    || w.StartsWith("Checkouts could not be read from '", StringComparison.Ordinal));
            }

            string text;
            if (IsComplete(status))
            {
                text = changes.Count == 0
                    ? "The repo matches " + target + "."
                    : changes.Count + " object(s) differ between " + target + " and the repo" + Sides(changes) + ".";
            }
            else if (changes.Count == 0)
            {
                text = "The comparison with " + target + " is incomplete (" + Summary(status)
                    + "). No difference was found in what was compared, which does not show that the repo and "
                    + target + " are the same; the details are in Output.";
            }
            else
            {
                text = changes.Count + " object(s) differ between " + target + " and the repo" + Sides(changes) + ". "
                    + "The comparison is incomplete (" + Summary(status) + "): there may be differences besides "
                    + "the ones listed; the details are in Output.";
            }

            if (pending.Count > 0)
            {
                text += " " + pending.Count + " migration script(s) have not run on " + target + " yet; Get latest runs them.";
            }

            if (warnings.Count > 0)
            {
                text += " " + string.Join(" ", warnings);
            }

            return text;
        }

        /// <summary>
        /// Whether the checkouts could be read, from the answer's `checkouts` object; null
        /// when an older sqlsc did not send one (then nothing is shown about them).
        /// </summary>
        public static CheckoutsInfo Checkouts(JObject status)
        {
            return CheckoutsInfo.From(status);
        }

        /// <summary>False only when sqlsc says the comparison left something out.</summary>
        public static bool IsComplete(JObject status)
        {
            var block = status?["completeness"] as JObject;
            return block == null || block.Value<bool?>("complete") != false;
        }

        /// <summary>One line per reason the comparison is incomplete, for the Output tab; empty when complete.</summary>
        public static string Details(JObject status)
        {
            if (IsComplete(status))
            {
                return string.Empty;
            }

            var lines = new List<string> { "The comparison is incomplete (" + Summary(status) + "):" };
            foreach (var reason in Reasons(status))
            {
                var where = reason.Value<string>("path");
                if (where == null)
                {
                    var paths = (reason["paths"] as JArray)?.Select(p => p.ToString()).ToList();
                    where = paths != null && paths.Count > 0 ? string.Join(", ", paths) : reason.Value<string>("type");
                }

                var detail = reason.Value<string>("detail");
                lines.Add("- " + (string.IsNullOrEmpty(where) ? string.Empty : where + ": ")
                    + (string.IsNullOrEmpty(detail) ? reason.Value<string>("kind") : detail));
            }

            return string.Join("\n", lines);
        }

        /// <summary>"1 object type(s) not read, 2 file(s) with an unresolved merge conflict", as the CLI says it.</summary>
        internal static string Summary(JObject status)
        {
            var reasons = Reasons(status).ToList();
            var parts = new List<string>();
            // Two failed reads of one type are two reasons and still one type left out.
            var types = reasons.Where(r => r.Value<string>("kind") == FacetUnread).Select(r => r.Value<string>("type")).Distinct().Count();
            var objects = reasons.Count(r => r.Value<string>("kind") == ObjectUnread);
            var conflicts = reasons.Count(r => r.Value<string>("kind") == MergeConflict);
            var history = reasons.Count(r => r.Value<string>("kind") == HistoryUnknown);
            if (types > 0)
            {
                parts.Add(types + " object type(s) not read");
            }

            if (objects > 0)
            {
                parts.Add(objects + " object(s) not read");
            }

            if (conflicts > 0)
            {
                parts.Add(conflicts + " file(s) with an unresolved merge conflict");
            }

            if (history > 0)
            {
                parts.Add("migration history not read");
            }

            var other = reasons.Count - reasons.Count(r => IsKnown(r.Value<string>("kind")));
            if (other > 0 || parts.Count == 0)
            {
                // A reason this add-in does not know yet (a newer sqlsc), or none listed at all.
                parts.Add(other > 0 ? other + " other reason(s)" : "sqlsc gave no reason");
            }

            return string.Join(", ", parts);
        }

        /// <summary>": 2 to commit, 1 to get latest, 1 changed on both sides", from the Changed in column.</summary>
        internal static string Sides(IList<ChangeInfo> changes)
        {
            var parts = new List<string>();
            var toCommit = changes.Count(c => c.Origin == "database");
            var toGet = changes.Count(c => c.IsFromRepo);
            var both = changes.Count(c => c.IsConflict);
            if (toCommit > 0)
            {
                parts.Add(toCommit + " to commit");
            }

            if (toGet > 0)
            {
                parts.Add(toGet + " to get latest");
            }

            if (both > 0)
            {
                parts.Add(both + " changed on both sides");
            }

            return parts.Count == 0 ? string.Empty : ": " + string.Join(", ", parts);
        }

        private static bool IsKnown(string kind)
        {
            return kind == FacetUnread || kind == ObjectUnread || kind == MergeConflict || kind == HistoryUnknown;
        }

        private static IEnumerable<JObject> Reasons(JObject status)
        {
            return TargetInfo.Items(status?["completeness"] as JObject, "reasons");
        }
    }
}
