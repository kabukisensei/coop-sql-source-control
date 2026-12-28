using System;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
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
    /// has an sqlsc.yml can be opened or edited through a reviewed sqlsc proposal.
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
        private SqlscClient editClient;
        private EditFlow review;
        private bool settingsMode;
        private bool editing;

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
            LocksNameBox.Text = TargetPlan.CheckoutName;
            LocksKindBox.ItemsSource = TargetKinds.ForCheckouts;
            LocksKindBox.SelectedItem = TargetKinds.Find(TargetKinds.AzureSql);

            ServerBox.TextChanged += OnServerChanged;
            DatabaseBox.TextChanged += OnAnswerChanged;
            TargetBox.TextChanged += OnAnswerChanged;
            KindBox.SelectionChanged += OnKindChanged;
            GitBox.Checked += OnAnswerChanged;
            GitBox.Unchecked += OnAnswerChanged;
            LocksNameBox.TextChanged += OnAnswerChanged;
            LocksServerBox.TextChanged += OnAnswerChanged;
            LocksDatabaseBox.TextChanged += OnAnswerChanged;
            LocksKindBox.SelectionChanged += OnAnswerChanged;

            ready = true;
            InferKind();
            Recompute();
        }

        /// <summary>The sqlsc.yml to open in the window, once the dialog has closed with true.</summary>
        public string ConfigPath { get; private set; }

        public string AddedTarget { get; private set; }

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

        private async void OnBrowse(object sender, RoutedEventArgs e)
        {
            try
            {
                if (ChooseFolder())
                {
                    await InspectFolderAsync();
                }
            }
            catch (Exception exc) when (!(exc is OutOfMemoryException))
            {
                ShowError(exc.Message);
            }
        }

        private bool ChooseFolder()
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
                    return false;
                }

                FolderBox.Text = dialog.SelectedPath;
            }

            ErrorBox.Visibility = Visibility.Collapsed;
            ReadFolder();
            Recompute();
            return true;
        }

        private async Task InspectFolderAsync()
        {
            AddButton.Visibility = Visibility.Collapsed;
            if (plan.Action != InitAction.OpenExisting || string.IsNullOrWhiteSpace(ServerBox.Text)
                || string.IsNullOrWhiteSpace(DatabaseBox.Text))
            {
                return;
            }

            ConfigPath = plan.ConfigPath;
            editClient = new SqlscClient(runner, ConfigPath);
            BeginEditRun("Reading local targets…");
            try
            {
                var result = await editClient.LocalTargetsAsync(running.Token);
                if (RepoActions.CanAdd(folderHasConfig, ServerBox.Text, DatabaseBox.Text, result))
                {
                    AddButton.Visibility = Visibility.Visible;
                }
                else if (!result.Ok)
                {
                    ShowError(result.ErrorMessage);
                }
            }
            finally
            {
                EndEditRun();
                CancelButton.Visibility = Visibility.Collapsed;
            }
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

            if (editing)
            {
                // Changing any field invalidates the review, including its file revision.
                review = null;
                ReviewPanel.Visibility = ApplyButton.Visibility = CopyButton.Visibility = Visibility.Collapsed;
                PreviewButton.Visibility = Visibility.Visible;
                ErrorBox.Visibility = Visibility.Collapsed;
                ProblemText.Text = string.Empty;
                return;
            }

            // Offered only for a folder that is not inside a Git repository (and has no repo of sqlsc's yet).
            var offerGit = FolderBox.Text.Trim().Length > 0 && !folderInGit && !folderHasConfig;
            GitBox.Visibility = offerGit ? Visibility.Visible : Visibility.Collapsed;
            var kind = KindBox.SelectedItem as TargetKind;
            var offerLocks = kind != null && !folderHasConfig;
            LocksWhyText.Text = (kind != null && !kind.Tables ? InitPlan.CheckoutDatabaseText + " " : "") + TargetPlan.CheckoutRule;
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
                    LocksName = offerLocks ? LocksNameBox.Text : null,
                    LocksServer = offerLocks ? LocksServerBox.Text : null,
                    LocksDatabase = offerLocks ? LocksDatabaseBox.Text : null,
                    LocksKind = offerLocks && locksKind != null ? locksKind.Name : null,
                },
                path => folderHasConfig);
            LocksGroup.Visibility = offerLocks && plan.Action != InitAction.OpenExisting ? Visibility.Visible : Visibility.Collapsed;
            WarningText.Text = plan.Warning ?? string.Empty;
            WarningText.Visibility = plan.Warning == null ? Visibility.Collapsed : Visibility.Visible;

            ShowSetup(plan.Action != InitAction.OpenExisting);
            PrimaryButton.Content = plan.PrimaryButton;
            PrimaryButton.IsEnabled = plan.Action != InitAction.Invalid;
            ExistingText.Text = InitPlan.ExistingRepoText + "\n" + plan.ConfigPath;
            ExistingText.Visibility = plan.Action == InitAction.OpenExisting ? Visibility.Visible : Visibility.Collapsed;
            ProblemText.Text = plan.Problem ?? string.Empty;
            CommandBox.Text = plan.CommandText;
            KindNote.Text = kind != null && kind.Name == TargetKinds.Infer(ServerBox.Text) ? TargetKinds.DetectedNote : string.Empty;
        }

        private void ShowSetup(bool show)
        {
            var visible = show ? Visibility.Visible : Visibility.Collapsed;
            InputsGrid.Visibility = CommandText.Visibility = CommandBox.Visibility = LocalOnlyText.Visibility = visible;
            CancelButton.Visibility = visible;
        }

        public static InitDialog RepoSettings(SqlscRunner runner, string path, CheckoutsInfo info)
        {
            var dialog = new InitDialog(runner, null, null, null)
            {
                Title = "Repo settings",
                ConfigPath = path,
                settingsMode = true,
                editClient = new SqlscClient(runner, path),
            };
            dialog.ShowSetup(false);
            dialog.PrimaryButton.Visibility = Visibility.Collapsed;
            dialog.CancelButton.Visibility = Visibility.Visible;
            dialog.CancelButton.Content = "Close";
            dialog.ProblemText.Text = "";
            dialog.SettingsText.Text = "Checkout database\n" + path + "\n" + RepoActions.Describe(info);
            dialog.SettingsText.Visibility = Visibility.Visible;
            if (RepoActions.CanSetCheckout(info))
            {
                dialog.SetCheckoutButton.Visibility = Visibility.Visible;
            }

            return dialog;
        }

        private void OnSetCheckout(object sender, RoutedEventArgs e)
        {
            editing = true;
            SetCheckoutButton.Visibility = Visibility.Collapsed;
            LocksGroup.Header = "Set checkout database";
            LocksGroup.Visibility = Visibility.Visible;
            CancelButton.Content = "Cancel";
            Recompute();
            LocksServerBox.Focus();
        }

        private async void OnAdd(object sender, RoutedEventArgs e)
        {
            try
            {
                editing = true;
                ExistingText.Visibility = AddButton.Visibility = PrimaryButton.Visibility = Visibility.Collapsed;
                InputsGrid.Visibility = CancelButton.Visibility = Visibility.Visible;
                BrowseButton.Visibility = Visibility.Collapsed;
                ServerBox.IsReadOnly = DatabaseBox.IsReadOnly = true;
                TargetBox.Text = RepoActions.SuggestedName(DatabaseBox.Text);
                Recompute();
                if (KindBox.SelectedItem != null)
                {
                    await PreviewAsync();
                }
                else
                {
                    ProblemText.Text = "Choose the kind of database and review the proposed target.";
                }
            }
            catch (Exception exc) when (!(exc is OutOfMemoryException))
            {
                ShowError(exc.Message);
            }
        }

        private async void OnPreview(object sender, RoutedEventArgs e)
        {
            try
            {
                await PreviewAsync();
            }
            catch (Exception exc) when (!(exc is OutOfMemoryException))
            {
                ShowError(exc.Message);
            }
        }

        private async Task PreviewAsync()
        {
            Recompute();
            var proposed = settingsMode
                ? new TargetPlan(LocksNameBox.Text, (LocksKindBox.SelectedItem as TargetKind)?.Name,
                    LocksServerBox.Text, LocksDatabaseBox.Text, true)
                : new TargetPlan(TargetBox.Text, (KindBox.SelectedItem as TargetKind)?.Name,
                    ServerBox.Text, DatabaseBox.Text, false);

            BeginEditRun("Checking the proposed changes…");
            try
            {
                var answer = await editClient.TargetsAddAsync(proposed, null, running.Token);
                review = new EditFlow(proposed, answer);
                if (!string.IsNullOrEmpty(review.Yaml))
                {
                    LocationText.Text = ConfigPath + "\n" + review.Location;
                    ReviewBox.Text = review.Review;
                    ReviewPanel.Visibility = Visibility.Visible;
                    PreviewButton.Visibility = Visibility.Collapsed;
                    if (review.CanConfirm)
                    {
                        ApplyButton.Visibility = Visibility.Visible;
                    }
                    else
                    {
                        CopyButton.Visibility = Visibility.Visible;
                    }
                }

                if (review.Problem != null)
                {
                    ShowError(review.Problem);
                }
            }
            finally
            {
                EndEditRun();
            }
        }

        private async void OnApply(object sender, RoutedEventArgs e)
        {
            try
            {
                if (review == null || !review.CanConfirm || running != null)
                {
                    return;
                }

                BeginEditRun("Applying the reviewed changes…");
                string problem;
                try
                {
                    problem = await review.ApplyAsync(true, editClient.TargetsAddAsync, editClient.LocksSetTargetAsync, running.Token);
                }
                finally
                {
                    EndEditRun();
                    ApplyButton.Visibility = Visibility.Collapsed;
                    PreviewButton.Visibility = Visibility.Visible;
                }

                if (problem == null)
                {
                    AddedTarget = settingsMode ? null : TargetBox.Text.Trim();
                    DialogResult = true;
                    return;
                }

                ShowError(problem);
                CopyButton.Visibility = Visibility.Visible;
            }
            catch (Exception exc) when (!(exc is OutOfMemoryException))
            {
                ShowError(exc.Message);
            }
        }

        private void OnCopy(object sender, RoutedEventArgs e)
        {
            try
            {
                Clipboard.SetText(review.Yaml);
                ProblemText.Text = "Copied. Merge the proposed settings into sqlsc.yml by hand.";
            }
            catch (Exception exc) when (!(exc is OutOfMemoryException))
            {
                ShowError("The clipboard is unavailable. Select and copy the proposal from the box.");
            }
        }

        private void BeginEditRun(string message)
        {
            running = new CancellationTokenSource();
            SetRunning(true);
            CancelButton.Visibility = Visibility.Visible;
            ProblemText.Text = message;
        }

        private void EndEditRun()
        {
            running.Dispose();
            running = null;
            SetRunning(false);
            ProblemText.Text = "";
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
                    await InspectFolderAsync();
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
                ReadFolder();
                Recompute();
                await InspectFolderAsync();
                ShowError(result.ErrorKind == ErrorKinds.Cancelled
                    ? "Cancelled. Look in the folder before trying again: sqlsc may have written some of its files."
                    : result.ErrorMessage ?? "sqlsc failed.");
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
                LocksServerBox, LocksDatabaseBox, LocksKindBox, LocksNameBox, AddButton, SetCheckoutButton,
                PreviewButton, ApplyButton, CopyButton,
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
