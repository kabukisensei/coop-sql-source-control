using System;
using System.IO;

namespace CoopSqlSourceControl.Core
{
    /// <summary>Where the "Open a repo's sqlsc.yml" dialog starts.</summary>
    public static class RepoFolder
    {
        /// <summary>How many folders above the open solution to look for sqlsc.yml.</summary>
        public const int Levels = 4;

        /// <summary>
        /// The folder holding sqlsc.yml at or above the open solution's folder (SSMS opens the
        /// SQL project inside the scripts folder, one level below sqlsc.yml: dev VM check,
        /// 2026-11-09), else the folder of the repo opened last, else null (the dialog's own
        /// choice).
        /// </summary>
        public static string StartFolder(string solutionFolder, string lastConfig, Func<string, bool> fileExists)
        {
            var folder = string.IsNullOrEmpty(solutionFolder) ? null : solutionFolder.TrimEnd('\\', '/');
            for (var level = 0; folder != null && level <= Levels; level++)
            {
                if (fileExists(Path.Combine(folder, "sqlsc.yml")))
                {
                    return folder;
                }

                folder = Path.GetDirectoryName(folder);
            }

            return string.IsNullOrEmpty(lastConfig) ? null : Path.GetDirectoryName(lastConfig);
        }

        /// <summary>
        /// Where the "Initialize SQL Source Control" dialog's folder browser starts: the open
        /// solution's folder when there is one, else the folder above the repo opened last
        /// (a new repo usually goes beside the others), else null (the dialog's own choice).
        /// </summary>
        public static string NewRepoStartFolder(string solutionFolder, string lastConfig)
        {
            if (!string.IsNullOrWhiteSpace(solutionFolder))
            {
                return solutionFolder;
            }

            var lastRepo = StartFolder(null, lastConfig, path => false);
            return string.IsNullOrEmpty(lastRepo) ? null : Path.GetDirectoryName(lastRepo);
        }

        /// <summary>
        /// True when the folder, or a folder above it, is a Git working copy: it holds a
        /// `.git` file (a worktree or a submodule) or a `.git` folder with a HEAD in it. A
        /// stray empty `.git` folder is not a repository, to git or to this. Only looks; the
        /// one question asked of the disk is whether a file exists.
        /// </summary>
        public static bool IsInsideGitRepo(string folder, Func<string, bool> fileExists)
        {
            var current = (folder ?? string.Empty).Trim();
            if (current.Length > 3)
            {
                current = current.TrimEnd('\\', '/');
            }

            // A path has far fewer levels than this; the count only guards against a loop.
            for (var level = 0; !string.IsNullOrEmpty(current) && level < 128; level++)
            {
                var git = Path.Combine(current, ".git");
                if (fileExists(git) || fileExists(Path.Combine(git, "HEAD")))
                {
                    return true;
                }

                current = Path.GetDirectoryName(current);
            }

            return false;
        }
    }
}
