using System;
using System.IO;
using System.Threading;
using System.Windows;
using System.Windows.Controls;
using CoopSqlSourceControl.Core;

namespace CoopSqlSourceControl
{
    /// <summary>
    /// "Initialize SQL Source Control": links a local folder to a database by running
    /// `sqlsc init` there. What the dialog will do for the answers on it is worked out by
    /// InitPlan (in Core, where it is tested); this only shows the plan and carries it out.
    ///
    /// Initialize writes local files and never touches the database. A folder that already
    /// has an sqlsc.yml is opened instead, and `--force` is never used.
    /// </summary>
    public partial class InitDialog : Window
    {
        private readonly SqlscRunner runner;
        private readonly string browseStart;
        private readonly bool ready;
        private bool settingKind;
        private bool kindPicked;

        // What the disk said about the chosen folder when it was chosen (and again when the
        // main button is clicked), so that typing in another box never waits on the disk.
        private bool folderHasConfig;
        private bool folderInGit;

        private InitPlan plan;
        private CancellationTokenSource running;

        /// <summary>
        /// `server` and `database` come from Object Explorer (then they are shown and cannot
        /// be edited) or are null (the window's button: the person types them).
        /// `browseStart` is where the folder browser opens.
        /// </summary>
        public InitDialog(SqlscRunner runner, string server, string database, string browseStart)
        {
            InitializeComponent();
            this.runner = runner;
            this.browseStart = browseStart;
            Title = InitPlan.Title + "...";
            LocalOnlyText.Text = InitPlan.LocalOnlyText;
            ExistingText.Text = InitPlan.ExistingRepoText;

            var fromObjectExplorer = !string.IsNullOrWhiteSpace(server) && !string.IsNullOrWhiteSpace(database);
            ServerBox.Text = server ?? string.Empty;
            DatabaseBox.Text = database ?? string.Empty;
            ServerBox.IsReadOnly = fromObjectExplorer;
            DatabaseBox.IsReadOnly = fromObjectExplorer;
            TargetBox.Text = InitPlan.DefaultTargetName;
            KindBox.ItemsSource = TargetKinds.All;
            LocksWhyText.Text = InitPlan.CheckoutDatabaseText;
            LocksKindBox.ItemsSource = TargetKinds.ForCheckouts;
            LocksKindBox.SelectedItem = TargetKinds.Find(TargetKinds.AzureSql);

            ServerBox.TextChanged += OnServerChanged;
            DatabaseBox.TextChanged += OnAnswerChanged;
            TargetBox.TextChanged += OnAnswerChanged;
            KindBox.SelectionChanged += OnKindChanged;
            GitBox.Checked += OnAnswerChanged;
            GitBox.Unchecked += OnAnswerChanged;
            LocksServerBox.TextChanged += OnAnswerChanged;
            LocksDatabaseBox.TextChanged += OnAnswerChanged;
            LocksKindBox.SelectionChanged += OnAnswerChanged;

            ready = true;
            InferKind();
            Recompute();
        }

        /// <summary>The sqlsc.yml to open in the window, once the dialog has closed with true.</summary>
        public string ConfigPath { get; private set; }

        private void OnServerChanged(object sender, RoutedEventArgs e)
        {
            InferKind();
            Recompute();
        }

        private void OnAnswerChanged(object sender, RoutedEventArgs e)
        {
            Recompute();
        }

        private void OnKindChanged(object sender, SelectionChangedEventArgs e)
        {
            if (!settingKind)
            {
                kindPicked = true; // from here on the person's choice stands, whatever the server's name says
            }

            Recompute();
        }

        /// <summary>
        /// Selects the kind the server's name shows (only Azure SQL is ever inferred), until
        /// the person has chosen one. The list is always there to confirm or change it.
        /// </summary>
        private void InferKind()
        {
            if (kindPicked)
            {
                return;
            }

            settingKind = true;
            try
            {
                KindBox.SelectedItem = TargetKinds.Find(TargetKinds.Infer(ServerBox.Text));
            }
            finally
            {
                settingKind = false;
            }
        }

        private void OnBrowse(object sender, RoutedEventArgs e)
        {
            using (var dialog = new System.Windows.Forms.FolderBrowserDialog())
            {
                dialog.Description = "The folder of the repo: sqlsc.yml and the object scripts go here.";
                dialog.ShowNewFolderButton = true;
                var start = FolderBox.Text.Length > 0 ? FolderBox.Text : browseStart;
                if (!string.IsNullOrEmpty(start) && Directory.Exists(start))
                {
                    dialog.SelectedPath = start;
                }

                if (dialog.ShowDialog() != System.Windows.Forms.DialogResult.OK)
                {
                    return;
                }

                FolderBox.Text = dialog.SelectedPath;
            }

            ErrorBox.Visibility = Visibility.Collapsed;
            ReadFolder();
            Recompute();
        }

        /// <summary>Asks the disk about the chosen folder: is sqlsc.yml there, is it inside a Git repository.</summary>
        private void ReadFolder()
        {
            folderHasConfig = false;
            folderInGit = false;
            var folder = FolderBox.Text.Trim();
            if (!InitPlan.IsFullPath(folder))
            {
                return;
            }

            try
            {
                folderHasConfig = File.Exists(Path.Combine(folder, InitPlan.ConfigName));
                folderInGit = RepoFolder.IsInsideGitRepo(folder, File.Exists);
            }
            catch (Exception exc) when (exc is ArgumentException || exc is NotSupportedException || exc is IOException)
            {
                // A path Windows cannot read as one: the plan says what is wrong with it.
            }
        }

        /// <summary>Works the plan out again from what is on the dialog, and shows it.</summary>
        private void Recompute()
        {
            if (!ready)
            {
                return;
            }

            // Offered only for a folder that is not inside a Git repository (and has no repo of sqlsc's yet).
            var offerGit = FolderBox.Text.Trim().Length > 0 && !folderInGit && !folderHasConfig;
            GitBox.Visibility = offerGit ? Visibility.Visible : Visibility.Collapsed;
            var kind = KindBox.SelectedItem as TargetKind;
            // The checkout database's boxes are for a kind that cannot hold the checkout table;
            // for any other kind they are hidden and what they hold is not used.
            var needsLocks = kind != null && !kind.Tables;
            var locksKind = LocksKindBox.SelectedItem as TargetKind;
            plan = InitPlan.Build(
                new InitRequest
                {
                    Server = ServerBox.Text,
                    Database = DatabaseBox.Text,
                    TargetName = TargetBox.Text,
                    Kind = kind == null ? null : kind.Name,
                    Folder = FolderBox.Text,
                    CreateGitRepo = offerGit && GitBox.IsChecked == true,
                    LocksServer = needsLocks ? LocksServerBox.Text : null,
                    LocksDatabase = needsLocks ? LocksDatabaseBox.Text : null,
                    LocksKind = needsLocks && locksKind != null ? locksKind.Name : null,
                },
                path => folderHasConfig);
            LocksGroup.Visibility = needsLocks && plan.Action != InitAction.OpenExisting ? Visibility.Visible : Visibility.Collapsed;
            WarningText.Text = plan.Warning ?? string.Empty;
            WarningText.Visibility = plan.Warning == null ? Visibility.Collapsed : Visibility.Visible;

            PrimaryButton.Content = plan.PrimaryButton;
            PrimaryButton.IsEnabled = plan.Action != InitAction.Invalid;
            ExistingText.Visibility = plan.Action == InitAction.OpenExisting ? Visibility.Visible : Visibility.Collapsed;
            ProblemText.Text = plan.Problem ?? string.Empty;
            CommandBox.Text = plan.CommandText;
            KindNote.Text = kind != null && kind.Name == TargetKinds.Infer(ServerBox.Text) ? TargetKinds.DetectedNote : string.Empty;
        }

        private async void OnPrimary(object sender, RoutedEventArgs e)
        {
            // async void: an exception escaping here would reach SSMS's dispatcher.
            try
            {
                var displayedAction = plan.Action;
                ReadFolder(); // the folder may have changed on disk since it was chosen
                Recompute();
                // An "Open it" click must never initialize a folder whose config disappeared.
                // Let the person see the new plan and any checkout warning first.
                if (plan.Action == InitAction.Invalid || plan.Action != displayedAction)
                {
                    return;
                }

                if (plan.Action == InitAction.OpenExisting)
                {
                    ConfigPath = plan.OpenAfter;
                    DialogResult = true;
                    return;
                }

                var chosen = plan;
                CliResult result;
                SetRunning(true);
                running = new CancellationTokenSource();
                try
                {
                    // The same async runner as every other command, so SSMS stays responsive.
                    result = await runner.RunAsync(chosen.ConfigPath, chosen.Arguments, running.Token);
                }
                finally
                {
                    var source = running;
                    running = null;
                    source.Dispose();
                    SetRunning(false);
                }

                if (result.Ok)
                {
                    ConfigPath = chosen.OpenAfter;
                    DialogResult = true;
                    return;
                }

                // sqlsc's own words, as they are. sqlsc.yml may be there all the same (git was
                // missing, or the run was stopped), so the folder is read again: the button
                // then offers to open it.
                ShowError(result.ErrorKind == ErrorKinds.Cancelled
                    ? "Cancelled. Look in the folder before trying again: sqlsc may have written some of its files."
                    : result.ErrorMessage ?? "sqlsc failed.");
                ReadFolder();
                Recompute();
            }
            catch (Exception exc) when (!(exc is OutOfMemoryException))
            {
                ShowError(exc.ToString());
            }
        }

        private void ShowError(string text)
        {
            ErrorBox.Text = text;
            ErrorBox.Visibility = Visibility.Visible;
        }

        private void SetRunning(bool isRunning)
        {
            foreach (var control in new Control[]
            {
                ServerBox, DatabaseBox, TargetBox, KindBox, BrowseButton, GitBox, PrimaryButton,
                LocksServerBox, LocksDatabaseBox, LocksKindBox,
            })
            {
                control.IsEnabled = !isRunning;
            }

            if (isRunning)
            {
                ErrorBox.Visibility = Visibility.Collapsed;
                ProblemText.Text = "Initializing… Cancel stops it.";
            }
        }

        /// <summary>
        /// Cancel, Esc and the window's X all end here. While sqlsc runs they stop it (the
        /// runner ends its whole process tree) and the dialog stays, to say what happened.
        /// </summary>
        private void OnClosing(object sender, System.ComponentModel.CancelEventArgs e)
        {
            var source = running;
            if (source != null)
            {
                e.Cancel = true;
                source.Cancel();
            }
        }
    }
}
