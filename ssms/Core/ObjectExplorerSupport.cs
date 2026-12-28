using System;
using System.Globalization;

namespace CoopSqlSourceControl.Core
{
    /// <summary>
    /// Everything about the right-click entry in Object Explorer that can be decided without
    /// SSMS: which host it is for, when to look for Object Explorer again, and whether the
    /// selected node gets the entry. ObjectExplorerHook (in the extension) does the part
    /// that needs SSMS, by reflection, and asks here for every decision.
    ///
    /// The entry is for SSMS 22 only. SSMS builds a node's right-click menu at run time and
    /// gives extensions no supported way into it, so the hook reaches SSMS internals that an
    /// update can change. When anything is not as expected the entry is simply not there,
    /// and the window's own button opens the same dialog.
    /// </summary>
    public static class ObjectExplorerSupport
    {
        /// <summary>The service SSMS answers for Object Explorer, looked up by name in the loaded assemblies.</summary>
        public const string ServiceTypeName = "Microsoft.SqlServer.Management.UI.VSIntegration.ObjectExplorer.IObjectExplorerService";

        /// <summary>The interface a selected node is read through (its UrnPath and Context).</summary>
        public const string NodeTypeName = "INodeInformation";

        /// <summary>The entry's text, with the three dots SSMS's own menus use for "opens a dialog".</summary>
        public const string MenuText = InitPlan.Title + "...";

        /// <summary>The entry's name in the menu: how the hook knows it has already added it.</summary>
        public const string MenuItemName = "CoopSqlSourceControlInitialize";

        public const string SeparatorName = "CoopSqlSourceControlSeparator";

        public const string HostProcess = "ssms";
        public const int SsmsMajor = 22;

        /// <summary>SSMS 22 runs on the Visual Studio 18 shell.</summary>
        public const int ShellMajor = 18;

        private const int QuickAttempts = 30;
        private const int SlowAttempts = 36;

        /// <summary>
        /// True when the host is SSMS 22. Three readings are taken, because none of them is
        /// documented for this purpose: the major version of the program file, of the
        /// product, and of the Visual Studio shell underneath. One that says 22 (18 for the
        /// shell) is enough; a reading that could not be taken is null.
        /// </summary>
        public static bool IsSupportedHost(string processName, int? fileMajor, int? productMajor, int? shellMajor)
        {
            return string.Equals((processName ?? string.Empty).Trim(), HostProcess, StringComparison.OrdinalIgnoreCase)
                && (fileMajor == SsmsMajor || productMajor == SsmsMajor || shellMajor == ShellMajor);
        }

        /// <summary>The one line that says why the entry was not set up on this host.</summary>
        public static string UnsupportedHostText(string processName, int? fileMajor, int? productMajor, int? shellMajor)
        {
            return "The \"" + MenuText + "\" entry in Object Explorer is for SSMS " + SsmsMajor + " only. This is "
                + (string.IsNullOrWhiteSpace(processName) ? "an unknown program" : processName.Trim())
                + " (file version " + Shown(fileMajor) + ", product version " + Shown(productMajor) + ", shell version " + Shown(shellMajor)
                + "), so the entry was not added. " + Fallback;
        }

        /// <summary>The one line for anything in SSMS that was not as expected.</summary>
        public static string NotAttachedText(string reason)
        {
            return "The \"" + MenuText + "\" entry in Object Explorer could not be set up ("
                + (string.IsNullOrWhiteSpace(reason) ? "no reason known" : reason.Trim()) + "). " + Fallback;
        }

        public const string Fallback = "The Initialize SQL Source Control button in the SQL Source Control window does the same.";

        /// <summary>The first number in a version such as `18.0.11205.157 D18.0`, or null when there is none.</summary>
        public static int? MajorOf(string version)
        {
            var text = (version ?? string.Empty).Trim();
            var end = 0;
            while (end < text.Length && text[end] >= '0' && text[end] <= '9')
            {
                end++;
            }

            int major;
            return end > 0 && end <= 4 && int.TryParse(text.Substring(0, end), NumberStyles.None, CultureInfo.InvariantCulture, out major)
                ? major
                : (int?)null;
        }

        /// <summary>
        /// How long to wait before attempt number `attempt` (0 is the first) to find Object
        /// Explorer, or null when it is time to give up. SSMS answers the service, and builds
        /// the tree, some time after the add-in loads, so one failed look means "not yet":
        /// a few seconds after loading, then every 2 seconds for a minute, then every 15
        /// seconds for nine more. Each look is a handful of reflection calls.
        /// </summary>
        public static TimeSpan? DelayBefore(int attempt)
        {
            if (attempt < 0)
            {
                return null;
            }

            if (attempt == 0)
            {
                return TimeSpan.FromSeconds(3);
            }

            if (attempt <= QuickAttempts)
            {
                return TimeSpan.FromSeconds(2);
            }

            return attempt <= QuickAttempts + SlowAttempts ? TimeSpan.FromSeconds(15) : (TimeSpan?)null;
        }

        /// <summary>
        /// True when the right-click menu gets the entry: exactly one node is selected and it
        /// is a user database (see NodeContextParser). Only string checks; never throws.
        /// </summary>
        public static bool OffersInitialize(int selectedCount, string urnPath, string context, out string server, out string database)
        {
            server = null;
            database = null;
            return selectedCount == 1 && NodeContextParser.IsUserDatabaseNode(urnPath, context, out server, out database);
        }

        private static string Shown(int? major)
        {
            return major.HasValue ? major.Value.ToString(CultureInfo.InvariantCulture) : "not known";
        }
    }
}
