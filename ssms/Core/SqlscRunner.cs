using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace CoopSqlSourceControl.Core
{
    /// <summary>What one `sqlsc --json …` run returned.</summary>
    public sealed class CliResult
    {
        public CliResult(int exitCode, JObject json, string errorKind, string errorMessage)
            : this(exitCode, json, errorKind, errorMessage, null, null, null)
        {
        }

        public CliResult(int exitCode, JObject json, string errorKind, string errorMessage, string errorCode, string errorTarget, string errorAction)
        {
            ExitCode = exitCode;
            Json = json;
            ErrorKind = errorKind;
            ErrorMessage = errorMessage;
            ErrorCode = errorCode;
            ErrorTarget = errorTarget;
            ErrorAction = errorAction;
        }

        public int ExitCode { get; }

        /// <summary>The JSON document, or null when sqlsc printed none (it crashed or was not found).</summary>
        public JObject Json { get; }

        public string ErrorKind { get; }

        public string ErrorMessage { get; }

        /// <summary>The Entra error code sqlsc kept (AADSTS70043), or "timeout" for a sign-in that ran out of time; null when there is none or sqlsc is older.</summary>
        public string ErrorCode { get; }

        /// <summary>The name of the target the error is about; null when sqlsc did not say.</summary>
        public string ErrorTarget { get; }

        /// <summary>What fixes it, when sqlsc knows: "sign_in". Null otherwise.</summary>
        public string ErrorAction { get; }

        /// <summary>True when sqlsc reported `"ok": true`.</summary>
        public bool Ok => Json != null && Json.Value<bool?>("ok") == true;

        public static CliResult FromOutput(int exitCode, string stdout, string stderr)
        {
            JObject json = null;
            var text = (stdout ?? string.Empty).Trim();
            if (text.Length > 0)
            {
                try
                {
                    json = JObject.Parse(text);
                }
                catch (JsonReaderException)
                {
                    json = null;
                }
            }

            if (json == null)
            {
                var detail = FirstLines(string.IsNullOrWhiteSpace(stderr) ? text : stderr);
                return new CliResult(exitCode, null, "crash", "sqlsc stopped without an answer" + (detail.Length > 0 ? ": " + detail : "."));
            }

            var error = json["error"] as JObject;
            return error == null
                ? new CliResult(exitCode, json, null, null)
                : new CliResult(exitCode, json, error.Value<string>("kind"), error.Value<string>("message"), Text(error, "code"), Text(error, "target"), Text(error, "action"));
        }

        /// <summary>An optional text field of the error; null when it is absent, empty or not a plain value.</summary>
        private static string Text(JObject error, string name)
        {
            var value = error[name] as JValue;
            if (value == null || value.Type == JTokenType.Null)
            {
                return null;
            }

            var text = Convert.ToString(value.Value, CultureInfo.InvariantCulture);
            return string.IsNullOrWhiteSpace(text) ? null : text.Trim();
        }

        private static string FirstLines(string text)
        {
            var lines = (text ?? string.Empty).Split('\n').Select(l => l.TrimEnd('\r')).Where(l => l.Trim().Length > 0);
            return string.Join(" ", lines.Reverse().Take(3).Reverse()).Trim();
        }
    }

    /// <summary>Runs the sqlsc command line and reads its JSON. Every call is one process.</summary>
    public sealed class SqlscRunner
    {
        private readonly string executable;

        public SqlscRunner(string executable)
        {
            this.executable = executable;
        }

        public TimeSpan Timeout { get; set; } = TimeSpan.FromMinutes(10);

        /// <summary>Where sqlsc is: see SqlscLocation.Find. Returns null when it cannot be found.</summary>
        public static string Find(string configured)
        {
            var found = SqlscLocation.Find(configured);
            return found == null ? null : found.Path;
        }

        /// <summary>The version `sqlsc --version` prints, or null when it did not answer.</summary>
        public async Task<string> VersionAsync(CancellationToken cancellationToken)
        {
            var start = new ProcessStartInfo(executable, "--version")
            {
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8,
            };
            start.EnvironmentVariables["NO_COLOR"] = "1";
            using (var process = new Process { StartInfo = start })
            {
                try
                {
                    process.Start();
                }
                catch (System.ComponentModel.Win32Exception)
                {
                    return null;
                }

                var stdout = process.StandardOutput.ReadToEndAsync();
                var exited = Task.Run(() => process.WaitForExit(30000));
                var finished = await Task.WhenAny(exited, Task.Delay(System.Threading.Timeout.Infinite, cancellationToken)).ConfigureAwait(false);
                if (finished != exited || !exited.Result)
                {
                    TryKill(process);
                    return null;
                }

                return SqlscLocation.ParseVersion(await stdout.ConfigureAwait(false));
            }
        }

        public static IList<string> Arguments(string configPath, IEnumerable<string> command)
        {
            var args = new List<string> { "--json" };
            if (!string.IsNullOrEmpty(configPath))
            {
                args.Add("--config");
                args.Add(configPath);
            }

            args.AddRange(command);
            return args;
        }

        public async Task<CliResult> RunAsync(string configPath, IEnumerable<string> command, CancellationToken cancellationToken)
        {
            var args = Arguments(configPath, command);
            var start = new ProcessStartInfo(executable, CommandLine.Join(args))
            {
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8,
                StandardErrorEncoding = Encoding.UTF8,
                WorkingDirectory = string.IsNullOrEmpty(configPath)
                    ? Environment.CurrentDirectory
                    : Path.GetDirectoryName(Path.GetFullPath(configPath)),
            };
            start.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            start.EnvironmentVariables["NO_COLOR"] = "1";

            using (var process = new Process { StartInfo = start })
            {
                try
                {
                    process.Start();
                }
                catch (System.ComponentModel.Win32Exception exc)
                {
                    return new CliResult(-1, null, "not_found", "Could not start sqlsc (" + executable + "): " + exc.Message);
                }

                // Read both pipes at once, so a full stderr buffer can never stall the run.
                var stdout = process.StandardOutput.ReadToEndAsync();
                var stderr = process.StandardError.ReadToEndAsync();
                var exited = Task.Run(() => process.WaitForExit((int)Timeout.TotalMilliseconds));
                var finished = await Task.WhenAny(exited, Task.Delay(System.Threading.Timeout.Infinite, cancellationToken)).ConfigureAwait(false);
                if (finished != exited || !exited.Result)
                {
                    TryKill(process);
                    return finished != exited
                        ? new CliResult(-1, null, "cancelled", "Cancelled.")
                        : new CliResult(-1, null, "timeout", "sqlsc did not finish within " + Timeout.TotalMinutes + " minutes.");
                }

                return CliResult.FromOutput(process.ExitCode, await stdout.ConfigureAwait(false), await stderr.ConfigureAwait(false));
            }
        }

        /// <summary>
        /// Stops sqlsc and what it started. sqlsc.exe (pip's and pipx's alike) is a launcher
        /// whose child python.exe does the work, so killing only the launcher would leave a
        /// get-latest running against the database after the window said it stopped.
        /// </summary>
        private static void TryKill(Process process)
        {
            try
            {
                if (process.HasExited)
                {
                    return;
                }

                using (var taskkill = Process.Start(new ProcessStartInfo("taskkill.exe", "/T /F /PID " + process.Id)
                {
                    UseShellExecute = false,
                    CreateNoWindow = true,
                }))
                {
                    taskkill?.WaitForExit(10000);
                }

                if (!process.HasExited)
                {
                    process.Kill();
                }
            }
            catch (InvalidOperationException)
            {
            }
            catch (System.ComponentModel.Win32Exception)
            {
            }
        }
    }
}
