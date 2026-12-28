using System;
using System.ComponentModel.Design;
using System.Runtime.InteropServices;
using System.Threading;
using CoopSqlSourceControl.Core;
using Microsoft.VisualStudio.Shell;
using Microsoft.VisualStudio.Shell.Interop;
using Task = System.Threading.Tasks.Task;

namespace CoopSqlSourceControl
{
    /// <summary>
    /// Adds Tools > SQL Source Control, which opens the window. Everything the
    /// window does goes through the sqlsc command line, so the add-in and the CLI
    /// always agree.
    ///
    /// The package also loads by itself when SSMS starts (in the background, so it
    /// does not hold SSMS up), for one reason: the "Initialize SQL Source Control..."
    /// entry on a database in Object Explorer has to be there before anything of the
    /// add-in has been used (see ObjectExplorerHook).
    /// </summary>
    [PackageRegistration(UseManagedResourcesOnly = true, AllowsBackgroundLoading = true)]
    [InstalledProductRegistration("Coop SQL Source Control", "Source control for SQL Server, Azure SQL and Fabric, through sqlsc.", "1.0.8")]
    [ProvideMenuResource("Menus.ctmenu", 1)]
    [ProvideToolWindow(typeof(SourceControlWindow), Style = VsDockStyle.Tabbed, Window = "3ae79031-e1bc-11d0-8f78-00a0c9110057")]
    [ProvideAutoLoad(UIContextGuids80.NoSolution, PackageAutoLoadFlags.BackgroundLoad)]
    [ProvideAutoLoad(UIContextGuids80.SolutionExists, PackageAutoLoadFlags.BackgroundLoad)]
    [Guid(PackageIds.PackageGuidString)]
    public sealed class SqlSourceControlPackage : AsyncPackage
    {
        protected override async Task InitializeAsync(CancellationToken cancellationToken, IProgress<ServiceProgressData> progress)
        {
            await JoinableTaskFactory.SwitchToMainThreadAsync(cancellationToken);
            // Not awaited: looking for Object Explorer takes its time, and must not hold up loading.
            _ = JoinableTaskFactory.RunAsync(HookObjectExplorerAsync);
            var commands = await GetServiceAsync(typeof(IMenuCommandService)) as OleMenuCommandService;
            if (commands == null)
            {
                return;
            }

            var open = new MenuCommand(
                (sender, args) => { _ = JoinableTaskFactory.RunAsync(ShowWindowAsync); },
                new CommandID(PackageIds.CommandSet, PackageIds.OpenWindowCommand));
            commands.AddCommand(open);
        }

        /// <summary>
        /// Sets up the right-click entry on a database in Object Explorer, on SSMS 22 only.
        /// Never throws: when the host is another one, or SSMS is not as expected, one line
        /// says so (ObjectExplorerHook.Note) and the window's own button is the way in.
        /// </summary>
        private async Task HookObjectExplorerAsync()
        {
            try
            {
                await JoinableTaskFactory.SwitchToMainThreadAsync(DisposalToken);
                string processName = null;
                int? fileMajor = null;
                int? productMajor = null;
                int? shellMajor = null;
                try
                {
                    using (var process = System.Diagnostics.Process.GetCurrentProcess())
                    {
                        processName = process.ProcessName;
                        var version = process.MainModule.FileVersionInfo;
                        fileMajor = version.FileMajorPart;
                        productMajor = version.ProductMajorPart;
                    }
                }
                catch (Exception)
                {
                    // A reading that cannot be taken stays unknown; the shell's version may still tell.
                }

                var shell = await GetServiceAsync(typeof(SVsShell)) as IVsShell;
                object release;
                if (shell != null && shell.GetProperty((int)__VSSPROPID5.VSSPROPID_ReleaseVersion, out release) == 0)
                {
                    shellMajor = ObjectExplorerSupport.MajorOf(release as string);
                }

                if (!ObjectExplorerSupport.IsSupportedHost(processName, fileMajor, productMajor, shellMajor))
                {
                    ObjectExplorerHook.Say(ObjectExplorerSupport.UnsupportedHostText(processName, fileMajor, productMajor, shellMajor));
                    return;
                }

                await new ObjectExplorerHook(this, InitializeFromObjectExplorerAsync).RunAsync(DisposalToken);
            }
            catch (OperationCanceledException)
            {
                // SSMS is closing.
            }
            catch (Exception exc)
            {
                ObjectExplorerHook.Say(ObjectExplorerSupport.NotAttachedText(exc.GetType().Name + ": " + exc.Message));
            }
        }

        /// <summary>Opens the window, then its Initialize dialog for the database that was right-clicked.</summary>
        private async Task InitializeFromObjectExplorerAsync(string server, string database)
        {
            await JoinableTaskFactory.SwitchToMainThreadAsync(DisposalToken);
            var window = await ShowToolWindowAsync(typeof(SourceControlWindow), 0, true, DisposalToken);
            var control = window == null ? null : window.Content as SourceControlControl;
            if (control != null)
            {
                await control.InitializeFromObjectExplorerAsync(server, database);
            }
        }

        private async Task ShowWindowAsync()
        {
            await JoinableTaskFactory.SwitchToMainThreadAsync(DisposalToken);
            var window = await ShowToolWindowAsync(typeof(SourceControlWindow), 0, true, DisposalToken);
            if (window == null)
            {
                throw new NotSupportedException("Cannot create the SQL Source Control window.");
            }
        }
    }
}
