using System;
using System.Reflection;
using System.Threading;
using CoopSqlSourceControl.Core;
using Microsoft.VisualStudio.Shell;
using Task = System.Threading.Tasks.Task;
using WinForms = System.Windows.Forms;

namespace CoopSqlSourceControl
{
    /// <summary>
    /// Adds "Initialize SQL Source Control..." to the right-click menu of a user database in
    /// Object Explorer. SSMS 22 only.
    ///
    /// SSMS builds that menu at run time as a WinForms ContextMenuStrip; a .vsct command
    /// table cannot reach it. So this asks SSMS for its Object Explorer service, reads the
    /// service's non-public `Tree` (the WinForms TreeView), and adds one item whenever the
    /// tree is given a new menu. All of that is SSMS internals, which an update can change.
    ///
    /// The add-in is built without any SSMS assembly, so nothing here names an SSMS type at
    /// compile time: the service type, GetSelectedNodes and a node's UrnPath and Context are
    /// all found by reflection, and this is the only class that does so. Whether a node gets
    /// the entry is decided in Core (ObjectExplorerSupport, NodeContextParser).
    ///
    /// When anything is not as expected, one line is written (see Note) and nothing else
    /// happens: no exception reaches SSMS, and nothing is guessed. The window's own
    /// button opens the same dialog.
    /// </summary>
    internal sealed class ObjectExplorerHook
    {
        private const string LogSource = "Coop SQL Source Control";

        private readonly System.IServiceProvider services;
        private readonly Func<string, string, Task> initialize;
        private object service;
        private MethodInfo getSelectedNodes;
        private WinForms.TreeView tree;
        private bool hopeless;
        private bool reported;

        /// <summary>
        /// `services` answers SSMS's services (the package). `initialize` opens the dialog
        /// for a server and a database; it is called on the main thread.
        /// </summary>
        public ObjectExplorerHook(System.IServiceProvider services, Func<string, string, Task> initialize)
        {
            this.services = services;
            this.initialize = initialize;
        }

        /// <summary>
        /// Why the entry is not there, as one line, or null when nothing has gone wrong. The
        /// window shows it in Output; it also goes to the Visual Studio activity log.
        /// </summary>
        public static string Note { get; private set; }

        /// <summary>Writes the one line: remembered for the window's Output, and sent to the activity log.</summary>
        public static void Say(string line)
        {
            Note = line;
            try
            {
                ActivityLog.TryLogWarning(LogSource, line);
            }
            catch (Exception)
            {
                // Not being able to log is not worth an exception inside SSMS.
            }
        }

        /// <summary>
        /// Looks for Object Explorer until it is found or it is time to give up (see
        /// ObjectExplorerSupport.DelayBefore), without ever blocking SSMS: each look is a few
        /// reflection calls on the main thread, and the waiting in between is a timer.
        /// </summary>
        public async Task RunAsync(CancellationToken cancellation)
        {
            try
            {
                string missing = null;
                for (var attempt = 0; !hopeless; attempt++)
                {
                    var delay = ObjectExplorerSupport.DelayBefore(attempt);
                    if (delay == null)
                    {
                        break;
                    }

                    await Task.Delay(delay.Value, cancellation);
                    await ThreadHelper.JoinableTaskFactory.SwitchToMainThreadAsync(cancellation);
                    missing = TryAttach();
                    if (missing == null)
                    {
                        return;
                    }
                }

                Say(ObjectExplorerSupport.NotAttachedText(missing));
            }
            catch (OperationCanceledException)
            {
                // SSMS is closing.
            }
            catch (Exception exc)
            {
                Say(ObjectExplorerSupport.NotAttachedText(exc.GetType().Name + ": " + exc.Message));
            }
        }

        /// <summary>
        /// One look. Returns null once the tree's menu is being watched, else what is still
        /// missing. `hopeless` is set when waiting cannot help (SSMS is not shaped as expected).
        /// </summary>
        private string TryAttach()
        {
            ThreadHelper.ThrowIfNotOnUIThread();
            if (service == null)
            {
                var type = FindServiceType();
                if (type == null)
                {
                    return "the type " + ObjectExplorerSupport.ServiceTypeName + " is not loaded";
                }

                var found = services.GetService(type);
                if (found == null)
                {
                    return "SSMS did not answer its Object Explorer service";
                }

                var method = type.GetMethod("GetSelectedNodes");
                if (method == null || method.GetParameters().Length != 2)
                {
                    hopeless = true;
                    return "the Object Explorer service has no GetSelectedNodes with two arguments";
                }

                service = found;
                getSelectedNodes = method;
            }

            var property = service.GetType().GetProperty("Tree", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public);
            if (property == null)
            {
                hopeless = true;
                return "the Object Explorer service has no Tree property";
            }

            var value = property.GetValue(service, null);
            if (value == null)
            {
                return "Object Explorer has no tree yet";
            }

            var control = value as WinForms.TreeView;
            if (control == null)
            {
                hopeless = true;
                return "Object Explorer's tree is a " + value.GetType().FullName + ", not a WinForms TreeView";
            }

            control.ContextMenuStripChanged += OnContextMenuChanged;
            tree = control;
            return null;
        }

        private static Type FindServiceType()
        {
            foreach (var assembly in AppDomain.CurrentDomain.GetAssemblies())
            {
                try
                {
                    var type = assembly.GetType(ObjectExplorerSupport.ServiceTypeName, false);
                    if (type != null)
                    {
                        return type;
                    }
                }
                catch (Exception)
                {
                    // An assembly that cannot be asked is not the one.
                }
            }

            return null;
        }

        /// <summary>
        /// SSMS has given the tree a menu, which it does on every right-click. This runs
        /// inside SSMS's own click handling: nothing may escape it, and it does nothing slow
        /// (no disk, no network, no database; only reflection and string checks).
        /// </summary>
        private void OnContextMenuChanged(object sender, EventArgs e)
        {
            try
            {
                var menu = tree == null ? null : tree.ContextMenuStrip;
                if (menu == null || menu.Items.ContainsKey(ObjectExplorerSupport.MenuItemName))
                {
                    return;
                }

                string server;
                string database;
                if (!SelectedUserDatabase(out server, out database))
                {
                    return;
                }

                var item = new WinForms.ToolStripMenuItem(ObjectExplorerSupport.MenuText)
                {
                    Name = ObjectExplorerSupport.MenuItemName,
                    Tag = ObjectExplorerSupport.MenuItemName,
                };
                MatchLook(item, menu);
                item.Click += (clicked, args) => Open(server, database);
                menu.Items.Add(new WinForms.ToolStripSeparator { Name = ObjectExplorerSupport.SeparatorName });
                menu.Items.Add(item);
            }
            catch (Exception exc)
            {
                ReportOnce(exc);
            }
        }

        /// <summary>True when exactly one node is selected and Core says it is a user database.</summary>
        private bool SelectedUserDatabase(out string server, out string database)
        {
            server = null;
            database = null;
            // GetSelectedNodes(out int count, out INodeInformation[] nodes)
            var arguments = new object[] { null, null };
            getSelectedNodes.Invoke(service, arguments);
            var nodes = arguments[1] as Array;
            if (!(arguments[0] is int) || nodes == null || nodes.Length != 1)
            {
                return false;
            }

            var node = nodes.GetValue(0);
            if (node == null)
            {
                return false;
            }

            return ObjectExplorerSupport.OffersInitialize((int)arguments[0], Text(node, "UrnPath"), Text(node, "Context"), out server, out database);
        }

        /// <summary>A text property of a node, read through INodeInformation when the node has that interface.</summary>
        private static string Text(object node, string name)
        {
            var type = node.GetType();
            PropertyInfo property = null;
            foreach (var contract in type.GetInterfaces())
            {
                if (contract.Name == ObjectExplorerSupport.NodeTypeName)
                {
                    property = contract.GetProperty(name);
                    break;
                }
            }

            if (property == null)
            {
                property = type.GetProperty(name, BindingFlags.Instance | BindingFlags.Public);
            }

            var value = property == null ? null : property.GetValue(node, null);
            return value == null ? null : value.ToString();
        }

        /// <summary>
        /// Gives the new item the colours and font of the items SSMS put in the same menu, so
        /// that it looks like them in every theme. With no item to copy from, a dark tree's
        /// colours are used: the system's own would be dark text on a dark menu.
        /// </summary>
        private void MatchLook(WinForms.ToolStripItem item, WinForms.ContextMenuStrip menu)
        {
            foreach (WinForms.ToolStripItem existing in menu.Items)
            {
                if (existing is WinForms.ToolStripMenuItem)
                {
                    item.ForeColor = existing.ForeColor;
                    item.BackColor = existing.BackColor;
                    item.Font = existing.Font;
                    return;
                }
            }

            if (tree.BackColor.GetBrightness() < 0.5f)
            {
                item.ForeColor = tree.ForeColor;
                item.BackColor = tree.BackColor;
            }
        }

        private void Open(string server, string database)
        {
            try
            {
                _ = ThreadHelper.JoinableTaskFactory.RunAsync(async () =>
                {
                    try
                    {
                        await initialize(server, database);
                    }
                    catch (Exception exc)
                    {
                        ReportOnce(exc);
                    }
                });
            }
            catch (Exception exc)
            {
                ReportOnce(exc);
            }
        }

        /// <summary>One line for the first thing that goes wrong; a menu is opened too often to write one each time.</summary>
        private void ReportOnce(Exception exc)
        {
            if (reported)
            {
                return;
            }

            reported = true;
            Say(ObjectExplorerSupport.NotAttachedText(exc.GetType().Name + ": " + exc.Message));
        }
    }
}
