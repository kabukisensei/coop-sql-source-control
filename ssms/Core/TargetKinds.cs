using System;
using System.Collections.Generic;
using System.Linq;

namespace CoopSqlSourceControl.Core
{
    /// <summary>One kind of database sqlsc can work with, as `--kind` names it.</summary>
    public sealed class TargetKind
    {
        public TargetKind(string name, string label, string defaultAuth, bool tables)
        {
            Name = name;
            Label = label;
            DefaultAuth = defaultAuth;
            Tables = tables;
        }

        /// <summary>What `sqlsc init --kind` takes: azure_sql, sql_server, ...</summary>
        public string Name { get; }

        /// <summary>What a person reads: Azure SQL Database, SQL Server, ...</summary>
        public string Label { get; }

        /// <summary>How sqlsc signs in to this kind when sqlsc.yml does not say: entra or windows.</summary>
        public string DefaultAuth { get; }

        /// <summary>
        /// Whether a database of this kind can hold tables of its own, and so the checkout
        /// table. False for a Lakehouse SQL endpoint and a Synapse serverless pool, which
        /// need a shared checkout database before Commit works.
        /// </summary>
        public bool Tables { get; }

        /// <summary>What the dialog's list shows (WPF and screen readers use ToString).</summary>
        public override string ToString() => Label;
    }

    /// <summary>
    /// The kinds of database, for the "Initialize SQL Source Control" dialog.
    ///
    /// This mirrors KINDS in src/coop_sqlsc/config.py (the name, `label`, `default_auth`
    /// and `tables` of every entry, in the same order). Update this list with config.py.
    /// TargetKindsTests and tests/test_ssms_init_dialog.py check that the two agree.
    /// </summary>
    public static class TargetKinds
    {
        public const string AzureSql = "azure_sql";

        /// <summary>`auth: entra`: the Azure CLI's sign-in, which `sqlsc sign-in` renews.</summary>
        public const string Entra = "entra";

        /// <summary>The note beside the kind when it was read off the server's name.</summary>
        public const string DetectedNote = "Detected from the server name";

        private const string AzureSqlHostSuffix = ".database.windows.net";

        public static readonly IList<TargetKind> All = new List<TargetKind>
        {
            new TargetKind("sql_server", "SQL Server", "windows", true),
            new TargetKind(AzureSql, "Azure SQL Database", Entra, true),
            new TargetKind("fabric_sql_database", "Fabric SQL database", Entra, true),
            new TargetKind("fabric_warehouse", "Fabric Warehouse", Entra, true),
            new TargetKind("fabric_lakehouse", "Fabric Lakehouse SQL endpoint", Entra, false),
            new TargetKind("synapse_serverless", "Synapse serverless SQL pool", Entra, false),
        }.AsReadOnly();

        /// <summary>The kinds a shared checkout database can be: the ones that hold tables.</summary>
        public static IList<TargetKind> ForCheckouts => All.Where(kind => kind.Tables).ToList().AsReadOnly();

        /// <summary>The kind with this name, or null when there is none.</summary>
        public static TargetKind Find(string name)
        {
            var wanted = (name ?? string.Empty).Trim();
            return All.FirstOrDefault(kind => string.Equals(kind.Name, wanted, StringComparison.Ordinal));
        }

        /// <summary>
        /// The kind a server's name shows, or null when the name does not show one. Only what
        /// is certain is inferred: a host ending `.database.windows.net` is Azure SQL. Every
        /// other host (SQL Server, Fabric, Synapse) is left for the person to choose.
        /// </summary>
        public static string Infer(string server)
        {
            var host = Host(server);
            return host.Length > AzureSqlHostSuffix.Length && host.EndsWith(AzureSqlHostSuffix, StringComparison.OrdinalIgnoreCase)
                ? AzureSql
                : null;
        }

        /// <summary>The host in a server name as people type it: without `tcp:`, a port or an instance name.</summary>
        internal static string Host(string server)
        {
            var host = (server ?? string.Empty).Trim();
            if (host.StartsWith("tcp:", StringComparison.OrdinalIgnoreCase))
            {
                host = host.Substring(4);
            }

            var end = host.IndexOfAny(new[] { ',', '\\' });
            return (end < 0 ? host : host.Substring(0, end)).Trim();
        }
    }
}
