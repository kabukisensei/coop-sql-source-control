"""What the SSMS add-in's "Initialize SQL Source Control" dialog relies on in sqlsc.

The dialog is C# and is not built or run by these tests. What they hold in place is the
other end: the table of kinds the add-in mirrors from config.py, the exact `sqlsc init`
command the dialog runs, and the target names it allows.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from coop_sqlsc import cli as cli_mod
from coop_sqlsc import config

SSMS_CORE = Path(__file__).resolve().parents[1] / "ssms" / "Core"
SERVER = "example-server.database.windows.net"


def mirrored_kinds() -> list[tuple[str, ...]]:
    """The rows of TargetKinds.All in ssms/Core/TargetKinds.cs, constants resolved."""
    source = (SSMS_CORE / "TargetKinds.cs").read_text(encoding="utf-8")
    constants = dict(re.findall(r'public const string (\w+) = "([^"]*)";', source))
    rows = re.findall(r"new TargetKind\(([^()]*)\),", source)
    assert rows, "TargetKinds.All was not found; has the table changed shape?"

    def value(text: str) -> str:
        text = text.strip()
        return text[1:-1] if text.startswith('"') else constants.get(text, text)

    return [tuple(value(part) for part in row.split(",")) for row in rows]


def test_the_add_in_lists_the_kinds_config_py_has_in_the_same_order():
    mirrored = mirrored_kinds()
    assert [row[0] for row in mirrored] == list(config.KINDS)


def test_each_mirrored_kind_has_the_label_and_default_auth_of_config_py():
    for name, label, default_auth, *_ in mirrored_kinds():
        assert label == config.KINDS[name]["label"], name
        assert default_auth == config.KINDS[name]["default_auth"], name
        assert default_auth in config.AUTH_MODES


def test_each_mirrored_kind_has_the_tables_flag_of_config_py():
    """`tables` False is what makes the dialog offer a shared checkout database, and what
    keeps such a kind out of the list of kinds a checkout database can be."""
    mirrored = mirrored_kinds()
    assert all(len(row) == 4 and row[3] in ("true", "false") for row in mirrored), mirrored
    for name, _label, _auth, tables in mirrored:
        assert (tables == "true") is config.KINDS[name]["tables"], name
    assert [row[0] for row in mirrored if row[3] == "false"] == ["fabric_lakehouse", "synapse_serverless"]


@pytest.mark.parametrize("kind", [name for name, caps in config.KINDS.items() if not caps["tables"]])
def test_the_dialogs_command_with_a_checkout_database_is_one_sqlsc_accepts(tmp_path, kind):
    """What InitPlan adds when the dialog's "Shared checkout database" boxes are filled in."""
    path = tmp_path / "sqlsc.yml"
    command = ["init", "--target", "dev", "--kind", kind, "--server", "<server>", "--database", "<database>"]
    command += ["--auth", "entra", "--locks-server", "<server>.database.windows.net", "--locks-database", "<database>"]
    command += ["--locks-kind", "azure_sql", "--git-init"]
    result = run("--json", "--config", str(path), *command)
    assert result.exit_code == 0, result.output
    done = json.loads(result.stdout)
    assert done["locks_target"] == "checkout-locks" and "warnings" not in done
    loaded = config.load(config_path=path)
    assert loaded.lock_target == "checkout-locks" and loaded.target().kind == kind
    checkout = loaded.target(loaded.lock_target)
    assert (checkout.kind, checkout.server, checkout.database) == (
        "azure_sql",
        "<server>.database.windows.net",
        "<database>",
    )


def test_the_dialogs_warning_says_what_init_says():
    """The dialog shows the warning before Initialize is clicked; `init` prints it after.
    One is C# and one is Python, so the sentence is held to the same words here."""
    plan = (SSMS_CORE / "InitPlan.cs").read_text(encoding="utf-8")
    declaration = plan.split("private const string CheckoutWarningFormat =", 1)[1].split(";", 1)[0]
    template = "".join(re.findall(r'"([^"]*)"', declaration))
    for kind, caps in config.KINDS.items():
        if not caps["tables"]:
            assert [template.format(caps["label"])] == cli_mod._init_warnings(Path("unused"), "dev", kind, "")


def test_copy_example_is_valid_checkout_yaml_with_placeholders(tmp_path):
    source = (SSMS_CORE / "CheckoutsBanner.cs").read_text(encoding="utf-8")
    declaration = source.split("public const string ExampleYaml =", 1)[1].split(";", 1)[0]
    example = "".join(json.loads(literal) for literal in re.findall(r'"[^"]*"', declaration))
    snippet = yaml.safe_load(example)
    assert snippet == {
        "locks": {"target": "checkout-locks"},
        "targets": {
            "checkout-locks": {
                "kind": "azure_sql",
                "server": "<server>.database.windows.net",
                "database": "<database>",
                "auth": "entra",
            }
        },
    }
    snippet["target"] = "dev"
    snippet["targets"]["dev"] = {"kind": "synapse_serverless", "server": "<server>", "database": "<database>"}
    path = tmp_path / "sqlsc.yml"
    path.write_text(yaml.safe_dump(snippet), encoding="utf-8")
    loaded = config.load(config_path=path)
    assert loaded.target().name == "dev"
    assert loaded.target(loaded.lock_target).kind == "azure_sql"


def run(*args: str):
    return CliRunner().invoke(cli_mod.main, list(args))


@pytest.mark.parametrize("kind", list(config.KINDS))
def test_the_command_the_dialog_runs_is_one_sqlsc_accepts(tmp_path, kind):
    """`--json --config <folder>/sqlsc.yml` from the runner, then the plan's arguments:
    `init --target --kind --server --database`, `--auth entra` only for a kind whose
    default it is, and `--git-init`."""
    path = tmp_path / "sqlsc.yml"
    command = ["init", "--target", "dev", "--kind", kind, "--server", SERVER, "--database", "Sales"]
    if config.KINDS[kind]["default_auth"] == "entra":
        command += ["--auth", "entra"]
    command += ["--git-init"]
    result = run("--json", "--config", str(path), *command)
    assert result.exit_code == 0, result.output
    done = json.loads(result.stdout)
    assert done["ok"] is True and done["config"] == str(path) and done["git_initialized"] is True
    target = config.load(config_path=path).target("dev")
    assert (target.kind, target.server, target.database) == (kind, SERVER, "Sales")
    assert target.auth == config.KINDS[kind]["default_auth"]
    assert target.auth != "entra-interactive"


def test_init_takes_no_json_of_its_own_so_the_dialog_leaves_it_to_the_runner(tmp_path):
    path = tmp_path / "sqlsc.yml"
    result = run("--config", str(path), "init", "--kind", "azure_sql", "--server", SERVER, "--database", "S", "--json")
    assert result.exit_code == 2 and "No such option" in result.output
    assert not path.exists()


def test_a_database_name_with_spaces_quotes_or_a_leading_dash_is_one_value(tmp_path):
    for index, database in enumerate(['My "odd" DB', "O'Brien's", "--force", "a/b]c"]):
        path = tmp_path / str(index) / "sqlsc.yml"
        path.parent.mkdir()
        named = ["--kind", "azure_sql", "--server", SERVER, "--database", database]
        result = run("--json", "--config", str(path), "init", "--target", "dev", *named, "--auth", "entra")
        assert result.exit_code == 0, result.output
        assert config.load(config_path=path).target("dev").database == database


@pytest.mark.parametrize("name", ["dev", "Dev-2", "test_env", "a.b", "prod", "x", "nothing", "online", "a" * 64])
def test_a_target_name_the_dialog_allows_reads_back_from_sqlsc_yml_as_itself(tmp_path, name):
    path = tmp_path / "sqlsc.yml"
    named = ["--kind", "azure_sql", "--server", SERVER, "--database", "Sales"]
    assert run("--json", "--config", str(path), "init", "--target", name, *named).exit_code == 0
    loaded = config.load(config_path=path)
    assert loaded.default_target == name and loaded.target().name == name


@pytest.mark.parametrize("name", ["true", "False", "yes", "No", "ON", "off", "NULL", "dev #1", "dev: x"])
def test_a_target_name_the_dialog_refuses_would_not_read_back(tmp_path, name):
    """sqlsc writes the name into sqlsc.yml as it is, and takes any name. These are why the
    dialog is stricter than the command line: `init` accepts each of them, and what it
    wrote then comes back from YAML as something else (true, nothing) or not at all, so no
    later command can use the repo. The dialog's own rule is simpler and stricter still:
    letters, digits, dots, dashes and underscores, starting with a letter."""
    path = tmp_path / "sqlsc.yml"
    named = ["--kind", "azure_sql", "--server", SERVER, "--database", "Sales"]
    assert run("--json", "--config", str(path), "init", "--target", name, *named).exit_code == 0
    try:
        survived = config.load(config_path=path).target().name == name
    except Exception:  # a ConfigError at best; a YAML word is not even that
        survived = False
    # Until #128 none of these survived. `init` quotes them now; the dialog's rule is still the stricter one.
    assert survived


# --- the add-in's own files, as far as they can be checked without building them ----------------

SSMS_EXTENSION = SSMS_CORE.parent / "Extension"
XAML_NS = "{http://schemas.microsoft.com/winfx/2006/xaml}"
EVENTS = ("Click", "Closing", "Loaded", "SelectionChanged", "MouseDoubleClick", "TextChanged", "Checked", "Unchecked")
# `SomethingBox.Text`, `OtherButton.Visibility`, ...: a control the code-behind expects the XAML to declare.
CONTROL_USE = re.compile(
    r"(?<![\w.])([A-Z]\w*(?:Box|Button|Text|Grid|Tab|Tabs|Note))\."
    r"(?:Text|Visibility|IsEnabled|IsReadOnly|Content|ItemsSource|SelectedItems?|IsChecked|IsSelected|Clear|Focus"
    r"|TextChanged|SelectionChanged|Checked|Unchecked)\b"
)


def xaml_files() -> list[Path]:
    return sorted(SSMS_EXTENSION.glob("*.xaml"))


def test_there_is_xaml_to_check():
    assert {path.name for path in xaml_files()} >= {"SourceControlControl.xaml", "InitDialog.xaml"}


@pytest.mark.parametrize("xaml", xaml_files(), ids=lambda path: path.name)
def test_the_xaml_is_well_formed_and_agrees_with_its_code_behind(xaml):
    """Not a build, which this machine cannot do, but the mistakes a build would catch
    first: XML that does not parse, an event handler the code-behind does not have, and a
    control the code-behind uses that the XAML does not name."""
    from xml.etree import ElementTree

    root = ElementTree.parse(xaml).getroot()
    code = xaml.with_name(xaml.name + ".cs").read_text(encoding="utf-8")
    assert root.get(f"{XAML_NS}Class").rsplit(".", 1)[-1] == xaml.stem
    assert f"partial class {xaml.stem} " in code and "InitializeComponent();" in code

    named = {element.get(f"{XAML_NS}Name") for element in root.iter()} - {None}
    assert len(named) == sum(1 for element in root.iter() if element.get(f"{XAML_NS}Name")), "a name is used twice"
    handlers = {element.get(event) for element in root.iter() for event in EVENTS} - {None}
    assert handlers, "no event handler was found in the XAML"
    for handler in sorted(handlers):
        assert re.search(rf"\bvoid {handler}\(object sender, ", code), f"{xaml.name} names {handler}, which is missing"

    used = set(CONTROL_USE.findall(code))
    used.update(re.findall(r"\b(\w+(?:Panel|Group))\.Visibility\b", code))
    assert used, "no control was found in the code-behind; has the pattern stopped matching?"
    assert used <= named, f"{xaml.name} does not name {sorted(used - named)}"


def test_the_project_file_lists_every_source_file_of_the_extension():
    """The extension's project is the old kind that names each file: one left out is not
    compiled, and the build then fails somewhere else."""
    project = (SSMS_EXTENSION / "CoopSqlSourceControl.Extension.csproj").read_text(encoding="utf-8")
    for source in SSMS_EXTENSION.glob("*.cs"):
        assert f'<Compile Include="{source.name}"' in project, source.name
    for xaml in xaml_files():
        assert f'<Page Include="{xaml.name}">' in project, xaml.name
        assert f"<DependentUpon>{xaml.name}</DependentUpon>" in project, xaml.name


def test_the_dialog_never_forces_and_runs_sqlsc_only_through_the_plan_and_the_runner():
    source = (SSMS_EXTENSION / "InitDialog.xaml.cs").read_text(encoding="utf-8")
    code = "\n".join(line for line in source.splitlines() if not line.strip().startswith("//"))  # comments aside
    assert "--force" not in code and "Process.Start" not in code and "ProcessStartInfo" not in code
    assert "InitPlan.Build(" in code and "runner.RunAsync(chosen.ConfigPath, chosen.Arguments" in code
    assert '"init"' not in code and '"--' not in code, "the command is built in Core, never in the dialog"
    window = (SSMS_EXTENSION / "SourceControlControl.xaml.cs").read_text(encoding="utf-8")
    assert "new InitDialog(" in window and "await OpenRepoAsync(dialog.ConfigPath);" in window


# --- the right-click entry in Object Explorer (SSMS 22 only) -------------------------------------


def code_of(name: str) -> str:
    """An extension source file without its comment lines."""
    source = (SSMS_EXTENSION / name).read_text(encoding="utf-8")
    return "\n".join(line for line in source.splitlines() if not line.strip().startswith("//"))


def test_async_window_handlers_catch_failures_through_the_last_refresh():
    source = code_of("SourceControlControl.xaml.cs")
    handlers = re.findall(r"private async void (\w+)\([^\n]*\)\n        \{(.*?)\n        \}", source, re.DOTALL)
    checked = set()
    for name, body in handlers:
        work = list(re.finditer(r"await (?:OpenRepoAsync|RefreshAsync|RunAsync|CheckinAsync)\(", body))
        work.extend(re.finditer(r"await DescribeSqlscAsync\(", body))
        work.sort(key=lambda match: match.start())
        if re.search(r"\bawait\b", body):
            assert re.search(r"\bcatch\s*\(", body), name
        if work:
            checked.add(name)
            assert "try" in body[: work[0].start()], name
            assert "catch (Exception" in body[work[-1].end() :], name
    assert "OnLocateSqlsc" in checked
    assert {"OnLoaded", "OnSignIn", "OnDiff", "OnCheckinLocks"} <= checked


def test_the_extension_names_no_ssms_assembly_at_compile_time():
    """CI builds the add-in with the Visual Studio SDK alone. Object Explorer is reached by
    reflection, with every SSMS name kept as text in Core."""
    project = (SSMS_EXTENSION / "CoopSqlSourceControl.Extension.csproj").read_text(encoding="utf-8")
    assert "SqlWorkbench" not in project and "Microsoft.SqlServer" not in project
    references = re.findall(r'<(?:Package)?Reference Include="([^"]+)"', project)
    assert "System.Windows.Forms" in references and "System.Drawing" in references
    assert [name for name in references if name.startswith("Microsoft.")] == [
        "Microsoft.CSharp",
        "Microsoft.VisualStudio.SDK",
        "Microsoft.VSSDK.BuildTools",
    ], "no new package or assembly from outside .NET and the Visual Studio SDK"
    for source in SSMS_EXTENSION.glob("*.cs"):
        code = code_of(source.name)
        assert "Microsoft.SqlServer" not in code, source.name
        assert "IObjectExplorerService" not in code and "INodeInformation" not in code, source.name
    support = (SSMS_CORE / "ObjectExplorerSupport.cs").read_text(encoding="utf-8")
    assert '"Microsoft.SqlServer.Management.UI.VSIntegration.ObjectExplorer.IObjectExplorerService"' in support


def test_only_the_hook_reflects_and_it_does_nothing_slow_in_a_right_click():
    hook = code_of("ObjectExplorerHook.cs")
    for asked_of_core in ("OffersInitialize(", "DelayBefore(", "ServiceTypeName", "MenuItemName", "MenuText"):
        assert f"ObjectExplorerSupport.{asked_of_core}" in hook
    for slow in ("File.", "Directory.", "Process.", "Thread.Sleep", ".Wait(", ".Result", "SqlConnection"):
        assert slow not in hook, slow
    assert hook.count("catch (Exception") >= 5, "every entry point from SSMS catches everything"
    for other in ("SqlSourceControlPackage.cs", "SourceControlControl.xaml.cs", "InitDialog.xaml.cs"):
        assert "BindingFlags" not in code_of(other) and "ContextMenuStrip" not in code_of(other), other


def test_the_right_click_entry_and_the_dialog_share_one_name():
    plan = (SSMS_CORE / "InitPlan.cs").read_text(encoding="utf-8")
    support = (SSMS_CORE / "ObjectExplorerSupport.cs").read_text(encoding="utf-8")
    assert 'public const string Title = "Initialize SQL Source Control";' in plan
    assert 'public const string MenuText = InitPlan.Title + "...";' in support
    window = (SSMS_EXTENSION / "SourceControlControl.xaml").read_text(encoding="utf-8")
    assert 'Content="Initialize SQL Source Control…"' in window
    dialog = (SSMS_EXTENSION / "InitDialog.xaml").read_text(encoding="utf-8")
    assert 'Title="Initialize SQL Source Control"' in dialog


def test_existing_repo_reviews_are_local_and_only_apply_on_the_confirmation_click():
    dialog = code_of("InitDialog.xaml.cs")
    window = code_of("SourceControlControl.xaml.cs")
    for source in (dialog, window):
        assert "File.Write" not in source and "File.Replace" not in source
    assert "await editClient.LocalTargetsAsync(" in dialog
    assert "RepoActions.CanAdd(" in dialog and "RepoActions.CanSetCheckout(" in dialog
    assert "await editClient.TargetsAddAsync(proposed, null," in dialog
    assert dialog.count("review.ApplyAsync(") == 1
    apply = dialog.split("private async void OnApply(", 1)[1].split("\n        }", 1)[0]
    assert "review.ApplyAsync(true, editClient.TargetsAddAsync, editClient.LocksSetTargetAsync" in apply
    assert "InitDialog.RepoSettings(" in window and "checkoutSettings = checkouts;" in window
    xaml = (SSMS_EXTENSION / "InitDialog.xaml").read_text(encoding="utf-8")
    assert 'x:Name="ReviewBox" IsReadOnly="True"' in xaml
    assert 'Content="Add to sqlsc.yml" Click="OnApply"' in xaml
