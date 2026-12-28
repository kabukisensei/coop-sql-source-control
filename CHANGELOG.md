# Changelog

All notable changes to sqlsc are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- On SQL Server, Azure SQL and a Fabric SQL database, `sqlsc.ObjectLock` stores
  `SchemaName`, `ObjectName` and `LockedBy` as `nvarchar` (128, 128 and 256), and
  the edit guard's `@owner` variable is `nvarchar` too.
  Those columns used to be `varchar`, which follows the database collation's code
  page, so under a Latin1 collation a name such as `dbo.売上` was stored as
  `dbo.??`: the lock could not be released, the edit guard compared the real name
  with `??` and never fired, and two names of the same length collided. On the
  first `ensure()` after upgrade (the first `sqlsc checkout`, or `sqlsc guard
  install`), an existing lock table is converted once, in a transaction: each of
  those columns that is still `varchar` is altered to `nvarchar` of the same
  length and nullability, and any primary key, unique constraint, index or other
  constraint that covers them is dropped and recreated around the change. The
  guard trigger is rewritten in that same upgrade when it still declares `@owner`
  as `varchar`. User-created statistics on those columns are dropped and
  recreated too, because SQL Server will not change the type while they exist.
  A second run does nothing. ASCII rows are unchanged. Names already stored as
  `?` cannot be recovered. The conversion needs `ALTER` permission. Without it
  the table is left as it is, sqlsc prints a warning (and a `warnings` entry
  with `--json`) and lock commands keep working as they do today. The warning
  is repeated on the next `ensure()` until a login that can `ALTER` the table
  runs it. If the columns convert but the login cannot change the guard
  trigger, or cannot see whether there is one, the trigger is left unchanged and
  a separate warning says so.
- A lock table in a Fabric Warehouse keeps its `varchar` columns and is not
  converted: a Warehouse has no `nvarchar` columns, and its `varchar` is UTF-8.
