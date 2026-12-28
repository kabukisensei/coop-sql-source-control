using System;
using System.Collections.Generic;
using System.Text;

namespace CoopSqlSourceControl.Core
{
    /// <summary>One level of an SMO URN: `Database[@Name='Sales']` is type Database with the name Sales.</summary>
    public sealed class UrnLevel
    {
        public UrnLevel(string type, string name)
        {
            Type = type;
            Name = name;
        }

        public string Type { get; }

        /// <summary>The level's @Name with `''` read back as one apostrophe; null when the level has none.</summary>
        public string Name { get; }
    }

    /// <summary>
    /// Reads what Object Explorer says about a node, as two plain strings: its `Context` (an
    /// SMO URN such as `Server[@Name='SRV01']/Database[@Name='Sales']`) and its `UrnPath`
    /// (the kinds along the way, `Server/Database`). No SMO or SSMS type is used, so this
    /// runs, and is tested, without SSMS. Nothing here throws: text that is not a URN gives
    /// null or false.
    /// </summary>
    public static class NodeContextParser
    {
        /// <summary>The UrnPath of a database node, a user database and a system one alike.</summary>
        public const string DatabasePath = "Server/Database";

        private static readonly string[] SystemDatabases = { "master", "model", "msdb", "tempdb" };

        /// <summary>
        /// The levels of a URN in order, or null when the text is not one. A name is read
        /// between its quotes, so it may hold `/`, `]`, spaces, and an apostrophe written `''`.
        /// </summary>
        public static IList<UrnLevel> Levels(string context)
        {
            if (string.IsNullOrWhiteSpace(context))
            {
                return null;
            }

            var text = context.Trim();
            var levels = new List<UrnLevel>();
            var pos = 0;
            while (true)
            {
                var start = pos;
                while (pos < text.Length && IsWord(text[pos]))
                {
                    pos++;
                }

                if (pos == start)
                {
                    return null; // no type name: an empty level, a stray character
                }

                var type = text.Substring(start, pos - start);
                string name = null;
                if (pos < text.Length && text[pos] == '[')
                {
                    pos++;
                    if (!ReadFilter(text, ref pos, out name))
                    {
                        return null;
                    }
                }

                levels.Add(new UrnLevel(type, name));
                if (pos == text.Length)
                {
                    return levels;
                }

                if (text[pos] != '/')
                {
                    return null;
                }

                pos++;
            }
        }

        /// <summary>
        /// The server and database a node belongs to: the names of the URN's first two levels
        /// when those are a Server and a Database. False for anything else.
        /// </summary>
        public static bool TryGetDatabase(string context, out string server, out string database)
        {
            server = null;
            database = null;
            var levels = Levels(context);
            if (levels == null || levels.Count < 2
                || !IsType(levels[0], "Server") || !IsType(levels[1], "Database")
                || string.IsNullOrWhiteSpace(levels[0].Name) || string.IsNullOrWhiteSpace(levels[1].Name))
            {
                return false;
            }

            server = levels[0].Name;
            database = levels[1].Name;
            return true;
        }

        /// <summary>
        /// True when the node is a user database itself: its UrnPath is exactly
        /// `Server/Database`, its Context names that server and database and nothing below
        /// them, and the database is not master, model, msdb or tempdb.
        /// </summary>
        public static bool IsUserDatabaseNode(string urnPath, string context, out string server, out string database)
        {
            server = null;
            database = null;
            if (urnPath == null || !string.Equals(urnPath.Trim(), DatabasePath, StringComparison.Ordinal))
            {
                return false;
            }

            var levels = Levels(context);
            if (levels == null || levels.Count != 2)
            {
                return false;
            }

            string foundServer;
            string foundDatabase;
            if (!TryGetDatabase(context, out foundServer, out foundDatabase))
            {
                return false;
            }

            if (IsSystemDatabase(foundDatabase))
            {
                return false;
            }

            server = foundServer;
            database = foundDatabase;
            return true;
        }

        /// <summary>True for master, model, msdb and tempdb, in any letter case.</summary>
        public static bool IsSystemDatabase(string database)
        {
            var name = (database ?? string.Empty).Trim();
            foreach (var system in SystemDatabases)
            {
                if (string.Equals(name, system, StringComparison.OrdinalIgnoreCase))
                {
                    return true;
                }
            }

            return false;
        }

        private static bool IsType(UrnLevel level, string type)
        {
            return string.Equals(level.Type, type, StringComparison.Ordinal);
        }

        private static bool IsWord(char ch)
        {
            return char.IsLetterOrDigit(ch) || ch == '_';
        }

        /// <summary>
        /// Reads a level's `[...]` from just after the `[` to just after its `]`, and gives
        /// the value of `@Name`. A `]` inside a quoted value is part of the value.
        /// </summary>
        private static bool ReadFilter(string text, ref int pos, out string name)
        {
            name = null;
            while (pos < text.Length)
            {
                var ch = text[pos];
                if (ch == ']')
                {
                    pos++;
                    return true;
                }

                if (ch == '\'')
                {
                    string skipped;
                    if (!ReadQuoted(text, ref pos, out skipped))
                    {
                        return false;
                    }

                    continue;
                }

                if (ch != '@')
                {
                    pos++;
                    continue;
                }

                var start = ++pos;
                while (pos < text.Length && IsWord(text[pos]))
                {
                    pos++;
                }

                var attribute = text.Substring(start, pos - start);
                SkipSpaces(text, ref pos);
                if (pos >= text.Length || text[pos] != '=')
                {
                    continue;
                }

                pos++;
                SkipSpaces(text, ref pos);
                if (pos < text.Length && text[pos] == '\'')
                {
                    string value;
                    if (!ReadQuoted(text, ref pos, out value))
                    {
                        return false;
                    }

                    if (name == null && string.Equals(attribute, "Name", StringComparison.OrdinalIgnoreCase))
                    {
                        name = value;
                    }
                }
            }

            return false; // the bracket never closed
        }

        /// <summary>Reads a quoted value from its opening quote to just after its closing one.</summary>
        private static bool ReadQuoted(string text, ref int pos, out string value)
        {
            var builder = new StringBuilder();
            pos++;
            while (pos < text.Length)
            {
                var ch = text[pos];
                if (ch != '\'')
                {
                    builder.Append(ch);
                    pos++;
                    continue;
                }

                if (pos + 1 < text.Length && text[pos + 1] == '\'')
                {
                    builder.Append('\'');
                    pos += 2;
                    continue;
                }

                pos++;
                value = builder.ToString();
                return true;
            }

            value = null;
            return false; // the quote never closed
        }

        private static void SkipSpaces(string text, ref int pos)
        {
            while (pos < text.Length && text[pos] == ' ')
            {
                pos++;
            }
        }
    }
}
